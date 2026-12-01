"""What the text at a position refers to (pure, standard library only): a URL name
(``reverse("blog:detail")``, ``{% url 'blog:detail' %}``) or a template name
(``render(request, "blog/list.html")``, ``template_name = …``, ``{% extends "base.html" %}``),
and the view that encloses a line of Python code."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from typing import Literal

from .django_map_backend.common import TEMPLATE_CALLS, URL_CALLS, looks_like_template, template_refs

type RefKind = Literal["url", "template"]

# a quoted string on one line (no triple quotes); prefixes r / u / b allowed
_STRING = re.compile(r"""(?<![\w'"])[rRuUbB]{0,2}(['"])((?:\\.|(?!\1)[^\\\n])*)\1""")
_IDENT_BEFORE = re.compile(r"([A-Za-z_][\w.]*)\s*$")
# template_name = "…" / template_name: str = "…" / template_name=["a.html", "…"
_TEMPLATE_KW = re.compile(
    r"""\btemplate_name\s*(?::[^=\n]*)?=\s*[\[(]?\s*(?:(['"])[^'"]*\1\s*,\s*)*$"""
)
_DTL_URL = re.compile(r"\{%-?\s*url\s+$")
_DTL_TEMPLATE = re.compile(r"\{%-?\s*(?:extends|include|import|from)\s+$")
_JINJA_URL = re.compile(r"\burl\s*\(\s*$")
_VIEWNAME_KW = re.compile(r"\b(?:viewname|to)\s*=\s*$")
# a string right after a template tag that names a URL / template, or after url(
_TAG_STRING = re.compile(
    r"""(?:\{%-?\s*(?:url|extends|include|import|from)\s+|\burl\s*\(\s*)"""
    r"""(?P<q>['"])(?P<name>[^'"\n]*)(?P=q)"""
)


@dataclass(frozen=True, slots=True)
class Ref:
    """``name`` (the string's text) at ``begin``..``end`` (character offsets of the text
    inside the quotes, in the whole buffer)."""

    kind: RefKind
    name: str
    begin: int
    end: int


def open_call(text: str) -> tuple[str, str] | None:
    """The innermost call still open at the end of ``text``: ``(name, its arguments so
    far)`` — ``name`` is the last part of a dotted name (``shortcuts.render`` → ``render``).
    Strings and brackets are skipped; None outside any call."""
    stack: list[int] = []
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "#":
            nl = text.find("\n", i)
            if nl < 0:
                break
            i = nl
        elif ch in "([{":
            stack.append(i)
        elif ch in ")]}" and stack:
            stack.pop()
        i += 1
    for idx in reversed(stack):
        if text[idx] != "(":
            continue
        m = _IDENT_BEFORE.search(text[:idx])
        if m is None:
            return None
        return m.group(1).rpartition(".")[2], text[idx + 1 :]
    return None


def _first_argument(args: str) -> bool:
    """The string starts the call's first argument (or ``viewname=`` / ``to=``)."""
    return not args.strip() or bool(_VIEWNAME_KW.search(args))


def python_ref(name: str, context: str) -> RefKind | None:
    """What a string with text ``name`` means in Python after ``context`` (the code
    before its opening quote)."""
    if _TEMPLATE_KW.search(context) and looks_like_template(name):
        return "template"
    call = open_call(context)
    if call is None:
        return None
    fn, args = call
    if fn in URL_CALLS and _first_argument(args):
        if "/" in name or not name or any(c.isspace() for c in name):
            return None  # redirect("/path/"), resolve_url("https://…"): a URL, not a name
        return "url"
    if fn in TEMPLATE_CALLS and looks_like_template(name):
        return "template"
    return None


def template_language_ref(name: str, context: str) -> RefKind | None:
    """What a string means in a Django / Jinja template after ``context``."""
    if _DTL_URL.search(context) or _JINJA_URL.search(context):
        return "url" if name and "/" not in name else None
    if _DTL_TEMPLATE.search(context) and looks_like_template(name):
        return "template"
    return None


def ref_at(
    line_text: str, line_begin: int, pos: int, *, syntax: str, before: str = ""
) -> Ref | None:
    """The reference whose string contains ``pos`` on a line. ``line_begin``: the line's
    offset in the buffer; ``before``: the text of the lines above (for calls that span
    lines); ``syntax``: ``"python"``, else template language (HTML)."""
    col = pos - line_begin
    if not 0 <= col <= len(line_text):
        return None
    if syntax != "python":
        # template tags sit inside HTML attributes (href="{% url 'x' %}"): look for them
        for m in _TAG_STRING.finditer(line_text):
            a, b = m.start("name"), m.end("name")
            if a <= col <= b:
                kind = template_language_ref(m.group("name"), line_text[: m.start("q")])
                return Ref(kind, m.group("name"), line_begin + a, line_begin + b) if kind else None
        return None
    for m in _STRING.finditer(line_text):
        a, b = m.start(2), m.end(2)
        if not a <= col <= b:
            continue
        name = m.group(2)
        quote_at = m.start(1)
        context = (before + "\n" if before else "") + line_text[:quote_at]
        kind = python_ref(name, context)
        if kind is None:
            return None
        return Ref(kind, name, line_begin + a, line_begin + b)
    return None


# == the view around a line =======================================================================
@dataclass(frozen=True, slots=True)
class EnclosingView:
    """The outermost class or function around a line (1-based ``line`` of its ``def``)."""

    qualname: str
    kind: Literal["class", "function"]
    line: int
    templates: tuple[str, ...]  # the template names written inside it


def enclosing_view(source: str, line: int) -> EnclosingView | None:
    """The top-level class / function that contains ``line`` (1-based) and the template
    names its code mentions (``render``, ``template_name`` …)."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        last = getattr(node, "end_lineno", None) or node.lineno
        if first <= line <= last:
            names = tuple(
                dict.fromkeys(
                    r["name"]
                    for r in template_refs(source)
                    if r["scope"] == node.name or r["scope"].startswith(node.name + ".")
                )
            )
            kind: Literal["class", "function"] = (
                "class" if isinstance(node, ast.ClassDef) else "function"
            )
            return EnclosingView(node.name, kind, node.lineno, names)
    return None
