"""The types of one source file, read with tree-sitter: classes, structs, enums, traits,
interfaces, unions — each with its bases, members and a *skeleton* (its source with the
bodies of its methods folded), plus the methods defined elsewhere for a type (Go
receivers, Rust ``impl`` blocks, C++ ``void A::f() {}``).

Runs in the backend (the plugin's environment has tree-sitter and the grammars). Python
3.10+ syntax.
"""

from __future__ import annotations

import importlib
import re
from dataclasses import asdict, dataclass, field
from typing import Any

LANG_OF_EXT = {
    ".py": "python",
    ".pyi": "python",
    ".go": "go",
    ".rs": "rust",
    ".c": "c",
    ".h": "cpp",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".c++": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".hxx": "cpp",
    ".ino": "cpp",
}
GRAMMARS = {
    "python": "tree_sitter_python",
    "go": "tree_sitter_go",
    "rust": "tree_sitter_rust",
    "c": "tree_sitter_c",
    "cpp": "tree_sitter_cpp",
}
FAMILY = {"c": "c", "cpp": "c", "python": "python", "go": "go", "rust": "rust"}
MAX_SKELETON_LINES = 120
FOLD = {"python": "...", "go": "{ … }", "rust": "{ … }", "c": "{ … }", "cpp": "{ … }"}


@dataclass
class Member:
    name: str
    kind: str  # method, field, variant, embed
    line: int  # 0-based
    signature: str


@dataclass
class TypeDef:
    name: str
    kind: str  # class, struct, enum, union, trait, interface, type
    lang: str
    line: int
    end_line: int
    bases: list[str] = field(default_factory=list)
    members: list[Member] = field(default_factory=list)
    skeleton: str = ""

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Attached:
    """A method (or a trait implementation) of ``type_name`` defined outside its body."""

    type_name: str
    member: Member | None = None
    implements: str | None = None  # Rust: impl Trait for Type


@dataclass
class FileSymbols:
    types: list[TypeDef] = field(default_factory=list)
    attached: list[Attached] = field(default_factory=list)


_parsers: dict[str, Any] = {}


def parser_for(lang: str) -> Any:
    if lang not in _parsers:
        ts = importlib.import_module("tree_sitter")
        grammar = importlib.import_module(GRAMMARS[lang])
        _parsers[lang] = ts.Parser(ts.Language(grammar.language()))
    return _parsers[lang]


def _text(src: bytes, node: Any) -> str:
    return src[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _one_line(text: str, limit: int = 160) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _signature(src: bytes, node: Any) -> str:
    body = node.child_by_field_name("body")
    end = body.start_byte if body is not None else node.end_byte
    head = src[node.start_byte : end].decode("utf-8", errors="replace")
    return _one_line(head.rstrip().rstrip(":{;").rstrip())


def _type_name(src: bytes, node: Any | None) -> str | None:
    """The plain name of a type expression: ``*S`` → S, ``P<T>`` → P, ``a::B`` → B."""
    if node is None:
        return None
    if node.type in ("type_identifier", "identifier", "field_identifier", "namespace_identifier"):
        return _text(src, node)
    for name in ("type", "name"):
        child = node.child_by_field_name(name)
        if child is not None and child is not node:
            found = _type_name(src, child)
            if found:
                return found
    for child in reversed(node.named_children):
        found = _type_name(src, child)
        if found:
            return found
    return None


def _skeleton(src: bytes, node: Any, lang: str, functions: list[Any]) -> str:
    """``node``'s text with the bodies of ``functions`` (its methods) folded."""
    parts: list[str] = []
    at = node.start_byte
    for fn in sorted(functions, key=lambda f: f.start_byte):
        body = fn.child_by_field_name("body")
        if body is None or body.start_byte < at:
            continue
        parts.append(src[at : body.start_byte].decode("utf-8", errors="replace"))
        parts.append(FOLD[lang])
        at = body.end_byte
    parts.append(src[at : node.end_byte].decode("utf-8", errors="replace"))
    lines = "".join(parts).splitlines()
    if len(lines) > MAX_SKELETON_LINES:
        lines = [*lines[:MAX_SKELETON_LINES], f"… ({len(lines) - MAX_SKELETON_LINES} more lines)"]
    return "\n".join(lines)


def extract(lang: str, src: bytes) -> FileSymbols:
    tree = parser_for(lang).parse(src)
    out = FileSymbols()
    walker = {"python": _python, "go": _go, "rust": _rust, "c": _c_like, "cpp": _c_like}[lang]
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if walker(src, node, lang, out):
            continue  # handled (nested types are visited by the walker's own push below)
        stack.extend(reversed(node.named_children))
    out.types.sort(key=lambda t: t.line)
    return out


# -- Python ------------------------------------------------------------------------------------
def _python(src: bytes, node: Any, lang: str, out: FileSymbols) -> bool:
    if node.type != "class_definition":
        return False
    name = _text(src, node.child_by_field_name("name"))
    bases: list[str] = []
    sup = node.child_by_field_name("superclasses")
    for arg in sup.named_children if sup is not None else []:
        if arg.type in ("identifier", "attribute", "subscript"):
            bases.append(_text(src, arg))
    members: list[Member] = []
    functions: list[Any] = []
    body = node.child_by_field_name("body")
    for stmt in body.named_children if body is not None else []:
        fn = stmt.child_by_field_name("definition") if stmt.type == "decorated_definition" else stmt
        if fn is not None and fn.type == "function_definition":
            functions.append(fn)
            members.append(
                Member(
                    _text(src, fn.child_by_field_name("name")),
                    "method",
                    fn.start_point[0],
                    _signature(src, fn),
                )
            )
        elif stmt.type == "expression_statement" and stmt.named_children:
            a = stmt.named_children[0]
            left = a.child_by_field_name("left") if a.type == "assignment" else None
            if left is not None and left.type == "identifier":
                members.append(
                    Member(_text(src, left), "field", a.start_point[0], _one_line(_text(src, a)))
                )
        elif stmt.type == "class_definition":
            _python(src, stmt, lang, out)
    out.types.append(
        TypeDef(
            name,
            "class",
            lang,
            node.start_point[0],
            node.end_point[0],
            bases,
            members,
            _skeleton(src, node, lang, functions),
        )
    )
    return True


# -- Go ----------------------------------------------------------------------------------------
def _go(src: bytes, node: Any, lang: str, out: FileSymbols) -> bool:
    if node.type == "method_declaration":
        recv = node.child_by_field_name("receiver")
        tname = (
            _type_name(src, recv.named_children[0].child_by_field_name("type"))
            if recv is not None and recv.named_children
            else None
        )
        if tname:
            out.attached.append(
                Attached(
                    tname,
                    Member(
                        _text(src, node.child_by_field_name("name")),
                        "method",
                        node.start_point[0],
                        _signature(src, node),
                    ),
                )
            )
        return True
    if node.type != "type_spec":
        return False
    name = _text(src, node.child_by_field_name("name"))
    t = node.child_by_field_name("type")
    kind = {"struct_type": "struct", "interface_type": "interface"}.get(t.type if t else "", "type")
    bases: list[str] = []
    members: list[Member] = []
    if t is not None and t.type == "struct_type":
        fields = next((c for c in t.named_children if c.type == "field_declaration_list"), None)
        for f in fields.named_children if fields is not None else []:
            if f.type != "field_declaration":
                continue
            names = [c for c in f.named_children if c.type == "field_identifier"]
            if not names:
                embedded = _type_name(src, f.child_by_field_name("type"))
                if embedded:
                    bases.append(embedded)
            for n in names:
                members.append(
                    Member(_text(src, n), "field", f.start_point[0], _one_line(_text(src, f)))
                )
    elif t is not None and t.type == "interface_type":
        for c in t.named_children:
            if c.type == "method_elem":
                members.append(
                    Member(
                        _text(src, c.child_by_field_name("name")),
                        "method",
                        c.start_point[0],
                        _one_line(_text(src, c)),
                    )
                )
            elif c.type == "type_elem":
                bases.append(_one_line(_text(src, c)))
    whole = (
        node.parent
        if node.parent is not None
        and node.parent.type == "type_declaration"
        and len(node.parent.named_children) == 1
        else node
    )
    out.types.append(
        TypeDef(
            name,
            kind,
            lang,
            whole.start_point[0],
            whole.end_point[0],
            bases,
            members,
            _skeleton(src, whole, lang, []),
        )
    )
    return True


# -- Rust --------------------------------------------------------------------------------------
RUST_TYPES = {
    "struct_item": "struct",
    "enum_item": "enum",
    "union_item": "union",
    "trait_item": "trait",
}


def _rust(src: bytes, node: Any, lang: str, out: FileSymbols) -> bool:
    if node.type == "impl_item":
        tname = _type_name(src, node.child_by_field_name("type"))
        trait = node.child_by_field_name("trait")
        body = node.child_by_field_name("body")
        if tname:
            if trait is not None:
                out.attached.append(Attached(tname, None, _one_line(_text(src, trait))))
            for fn in body.named_children if body is not None else []:
                if fn.type in ("function_item", "function_signature_item"):
                    sig = _signature(src, fn)
                    if trait is not None:
                        sig += f"  // impl {_one_line(_text(src, trait))}"
                    out.attached.append(
                        Attached(
                            tname,
                            Member(
                                _text(src, fn.child_by_field_name("name")),
                                "method",
                                fn.start_point[0],
                                sig,
                            ),
                        )
                    )
        return True
    if node.type not in RUST_TYPES:
        return False
    name = _text(src, node.child_by_field_name("name"))
    bases: list[str] = []
    bounds = node.child_by_field_name("bounds")
    for b in bounds.named_children if bounds is not None else []:
        bases.append(_one_line(_text(src, b)))
    members: list[Member] = []
    functions: list[Any] = []
    body = node.child_by_field_name("body")
    for c in body.named_children if body is not None else []:
        if c.type == "field_declaration":
            members.append(
                Member(
                    _text(src, c.child_by_field_name("name")),
                    "field",
                    c.start_point[0],
                    _one_line(_text(src, c)),
                )
            )
        elif c.type == "enum_variant":
            members.append(
                Member(
                    _text(src, c.child_by_field_name("name")),
                    "variant",
                    c.start_point[0],
                    _one_line(_text(src, c)),
                )
            )
        elif c.type in ("function_item", "function_signature_item"):
            functions.append(c)
            members.append(
                Member(
                    _text(src, c.child_by_field_name("name")),
                    "method",
                    c.start_point[0],
                    _signature(src, c),
                )
            )
    out.types.append(
        TypeDef(
            name,
            RUST_TYPES[node.type],
            lang,
            node.start_point[0],
            node.end_point[0],
            bases,
            members,
            _skeleton(src, node, lang, functions),
        )
    )
    return True


# -- C / C++ -----------------------------------------------------------------------------------
C_TYPES = {
    "struct_specifier": "struct",
    "class_specifier": "class",
    "union_specifier": "union",
    "enum_specifier": "enum",
}


def _declared_name(src: bytes, node: Any | None) -> str | None:
    """The identifier a (possibly pointer / array / function) declarator declares."""
    while node is not None:
        if node.type in (
            "field_identifier",
            "identifier",
            "type_identifier",
            "destructor_name",
            "operator_name",
            "qualified_identifier",
        ):
            if node.type == "qualified_identifier":
                inner = node.child_by_field_name("name")
                return _text(src, inner) if inner is not None else _text(src, node)
            return _text(src, node)
        node = node.child_by_field_name("declarator") or (
            node.named_children[0] if node.named_children else None
        )
    return None


def _function_declarator(node: Any | None) -> Any | None:
    while node is not None:
        if node.type == "function_declarator":
            return node
        node = node.child_by_field_name("declarator")
    return None


def _c_like(src: bytes, node: Any, lang: str, out: FileSymbols) -> bool:
    if node.type == "function_definition" and lang == "cpp":
        fd = _function_declarator(node.child_by_field_name("declarator"))
        target = fd.child_by_field_name("declarator") if fd is not None else None
        if target is not None and target.type == "qualified_identifier":
            scope = target.child_by_field_name("scope")
            tname = _type_name(src, scope)
            name = _declared_name(src, target)
            if tname and name:
                out.attached.append(
                    Attached(
                        tname, Member(name, "method", node.start_point[0], _signature(src, node))
                    )
                )
        return False
    if node.type not in C_TYPES:
        return False
    body = node.child_by_field_name("body")
    if body is None:
        return False  # a forward declaration / a use: struct pt *p;
    name_node = node.child_by_field_name("name")
    name = _text(src, name_node) if name_node is not None else None
    whole = node
    if node.parent is not None and node.parent.type == "type_definition":  # typedef struct {…} T;
        whole = node.parent
        name = name or _declared_name(src, node.parent.child_by_field_name("declarator"))
    if node.parent is not None and node.parent.type == "template_declaration":
        whole = node.parent
    if not name:
        return False
    bases: list[str] = []
    for c in node.named_children:
        if c.type == "base_class_clause":
            for b in c.named_children:
                if b.type != "access_specifier":
                    bases.append(_one_line(_text(src, b)))
    members: list[Member] = []
    functions: list[Any] = []
    nested: list[Any] = []
    for c in body.named_children:
        if c.type == "enumerator":
            members.append(
                Member(
                    _text(src, c.child_by_field_name("name")),
                    "variant",
                    c.start_point[0],
                    _one_line(_text(src, c)),
                )
            )
        elif c.type == "function_definition":
            functions.append(c)
            n = _declared_name(src, c.child_by_field_name("declarator"))
            members.append(Member(n or "?", "method", c.start_point[0], _signature(src, c)))
        elif c.type in ("field_declaration", "declaration"):
            decl = c.child_by_field_name("declarator")
            n = _declared_name(src, decl)
            inner = c.child_by_field_name("type")
            if (
                inner is not None
                and inner.type in C_TYPES
                and inner.child_by_field_name("body") is not None
            ):
                nested.append(inner)
            if n:
                kind = "method" if _function_declarator(decl) is not None else "field"
                members.append(
                    Member(n, kind, c.start_point[0], _one_line(_text(src, c).rstrip(";")))
                )
        elif c.type == "template_declaration":
            fn = next((x for x in c.named_children if x.type == "function_definition"), None)
            if fn is not None:
                functions.append(fn)
                members.append(
                    Member(
                        _declared_name(src, fn.child_by_field_name("declarator")) or "?",
                        "method",
                        fn.start_point[0],
                        _signature(src, fn),
                    )
                )
    for n in nested:
        _c_like(src, n, lang, out)
    out.types.append(
        TypeDef(
            name,
            C_TYPES[node.type],
            lang,
            whole.start_point[0],
            whole.end_point[0],
            bases,
            members,
            _skeleton(src, whole, lang, functions),
        )
    )
    return True
