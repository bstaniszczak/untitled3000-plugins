"""What both backends share — and the editor side (``main.py`` imports it too): the folder
with ``manage.py``, the settings module, the template references of Python code, the URL
name lookup. Standard library only, Python 3.10+ syntax (the project's Python runs it)."""

from __future__ import annotations

import ast
import os
import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

# folders never searched for manage.py / Python files of the project
SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        ".env",
        "node_modules",
        "__pycache__",
        ".tox",
        ".nox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "site-packages",
        "dist",
        "build",
        ".untitled",
        "static",
        "staticfiles",
        "media",
    }
)
MANAGE_DEPTH = 2  # manage.py is looked for in the root and up to two folders below it

# calls whose string arguments name a template / a URL pattern
TEMPLATE_CALLS = frozenset(
    {
        "render",
        "render_to_string",
        "render_to_response",
        "TemplateResponse",
        "SimpleTemplateResponse",
        "get_template",
        "select_template",
    }
)
URL_CALLS = frozenset({"reverse", "reverse_lazy", "redirect", "resolve_url"})
SETTINGS_VAR = "DJANGO_SETTINGS_MODULE"


def skipped_dir(name: str) -> bool:
    return name in SKIP_DIRS or name.startswith(".") or name.endswith(".egg-info")


def find_manage_dir(root: str, configured: str = "") -> str | None:
    """The folder with the project's ``manage.py``: ``configured`` (relative to ``root``)
    when given, else ``root`` itself, else the first one found up to two folders deep
    (sorted by name, so the answer is stable). None when there is none."""
    if configured:
        path = os.path.normpath(os.path.join(root, configured))
        return path if os.path.isdir(path) else None
    if os.path.isfile(os.path.join(root, "manage.py")):
        return root
    level = [root]
    for _ in range(MANAGE_DEPTH):
        below: list[str] = []
        for folder in level:
            try:
                names = sorted(os.listdir(folder))
            except OSError:
                continue
            for name in names:
                path = os.path.join(folder, name)
                if skipped_dir(name) or not os.path.isdir(path):
                    continue
                if os.path.isfile(os.path.join(path, "manage.py")):
                    return path
                below.append(path)
        level = below
    return None


def settings_from_manage(text: str) -> str | None:
    """``DJANGO_SETTINGS_MODULE`` as ``manage.py`` sets it:
    ``os.environ.setdefault("DJANGO_SETTINGS_MODULE", "mysite.settings")`` or
    ``os.environ["DJANGO_SETTINGS_MODULE"] = "…"``."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        m = re.search(r"""DJANGO_SETTINGS_MODULE['"]\s*,\s*['"]([\w.]+)['"]""", text)
        return m.group(1) if m else None
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "setdefault"
            and len(node.args) >= 2
            and const(node.args[0]) == SETTINGS_VAR
            and isinstance(const(node.args[1]), str)
        ):
            return str(const(node.args[1]))
        if isinstance(node, ast.Assign) and isinstance(const(node.value), str):
            for target in node.targets:
                if isinstance(target, ast.Subscript) and const(target.slice) == SETTINGS_VAR:
                    return str(const(node.value))
    return None


def settings_module(
    configured: str, manage_dir: str | None, environ: Mapping[str, str]
) -> tuple[str | None, str]:
    """``(module, where it came from)``: the ``django_map.settings_module`` setting, else
    what ``manage.py`` sets, else the environment's ``DJANGO_SETTINGS_MODULE``; ``(None,
    "")`` when none of them says."""
    if configured.strip():
        return configured.strip(), "setting"
    if manage_dir is not None:
        try:
            with open(os.path.join(manage_dir, "manage.py"), encoding="utf-8") as f:
                found = settings_from_manage(f.read())
        except (OSError, UnicodeDecodeError):
            found = None
        if found:
            return found, "manage.py"
    env = environ.get(SETTINGS_VAR, "").strip()
    if env:
        return env, "environment"
    return None, ""


def const(node: ast.AST | None) -> Any:
    return node.value if isinstance(node, ast.Constant) else None


def looks_like_template(value: Any) -> bool:
    """A string that can be a template name: no spaces, a dot in its last part."""
    if not isinstance(value, str) or not 0 < len(value) < 300:
        return False
    if any(c.isspace() for c in value) or value.startswith(("/", "http:", "https:")):
        return False
    return "." in value.rsplit("/", 1)[-1]


def call_name(func: ast.AST) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _strings(node: ast.AST | None) -> list[str]:
    """The string constants of ``node``: itself, or the items of a list / tuple."""
    if isinstance(node, (ast.List, ast.Tuple)):
        return [v for v in (const(e) for e in node.elts) if isinstance(v, str)]
    value = const(node)
    return [value] if isinstance(value, str) else []


def template_refs(source: str) -> list[dict[str, Any]]:
    """Template names in Python code: arguments of ``render`` / ``TemplateResponse`` /
    ``get_template`` / ``select_template`` / ``render_to_string`` …, ``template_name = …``
    and ``template_name=…`` keywords. Each ``{name, line (1-based), via, scope}``;
    ``scope`` is the dotted path of the enclosing class / function ("" at module level)."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    out: list[dict[str, Any]] = []

    def add(names: Iterable[str], line: int, via: str, scope: str) -> None:
        for n in names:
            if looks_like_template(n):
                out.append({"name": n, "line": line, "via": via, "scope": scope})

    def visit(node: ast.AST, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = scope
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = f"{scope}.{child.name}" if scope else child.name
            elif isinstance(child, ast.Call):
                name = call_name(child.func)
                if name in TEMPLATE_CALLS:
                    for arg in child.args[:2]:
                        add(_strings(arg), child.lineno, name, scope)
                for kw in child.keywords:
                    if kw.arg in ("template_name", "template"):
                        add(_strings(kw.value), kw.value.lineno, f"{kw.arg}=", scope)
            elif isinstance(child, (ast.Assign, ast.AnnAssign)):
                targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                if any(isinstance(t, ast.Name) and t.id == "template_name" for t in targets):
                    add(_strings(child.value), child.lineno, "template_name", scope)
            visit(child, inner)

    visit(tree, "")
    return out


def definitions(source: str) -> dict[str, int]:
    """``{dotted name: line}`` of the classes and functions in Python code (1-based)."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    out: dict[str, int] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}{child.name}"
                out.setdefault(name, child.lineno)
                if isinstance(child, ast.ClassDef):
                    visit(child, name + ".")

    visit(tree, "")
    return out


def decorators(source: str, qualname: str) -> list[str]:
    """The decorators written above the class / function ``qualname`` (as source text,
    outermost first); ``[]`` when there are none or it is not found."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    node: ast.AST = tree
    for part in qualname.split("."):
        found = None
        for child in ast.iter_child_nodes(node):
            if (
                isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and child.name == part
            ):
                found = child
        if found is None:
            return []
        node = found
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return []
    return [ast.unparse(d) for d in node.decorator_list]


def python_files(root: str) -> Iterator[str]:
    """The project's own ``.py`` files under ``root`` (no environments, caches …)."""
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not skipped_dir(d))
        for f in sorted(files):
            if f.endswith(".py"):
                yield os.path.join(folder, f)


# -- URL names ----------------------------------------------------------------------------------
def full_name(entry: Mapping[str, Any]) -> str | None:
    """``ns:name`` of a URL entry (its instance namespaces), None without a name."""
    name = entry.get("name")
    if not name:
        return None
    ns = [n for n in entry.get("namespaces", []) if n]
    return ":".join([*ns, str(name)])


def match_url_name(urls: Iterable[Mapping[str, Any]], name: str) -> list[Mapping[str, Any]]:
    """The URL entries ``reverse(name)`` can mean. Level by level, like Django: a namespace
    part names an instance namespace when one of that name exists there (an app's default
    instance is named like the app), else an application namespace — then every instance
    of that app is kept (Django picks the last deployed one)."""
    parts = name.strip().split(":")
    leaf, wanted = parts[-1], parts[:-1]
    candidates: list[Mapping[str, Any]] = []
    for u in urls:
        if u.get("name") == leaf and len(u.get("namespaces", [])) == len(wanted):
            candidates.append(u)

    def level(u: Mapping[str, Any], i: int) -> tuple[str, str]:
        namespaces = list(u.get("namespaces", []))
        apps = list(u.get("app_names", []))
        if len(apps) != len(namespaces):
            apps = namespaces
        return namespaces[i], apps[i]

    for i, w in enumerate(wanted):
        by_instance = [u for u in candidates if level(u, i)[0] == w]
        candidates = by_instance or [u for u in candidates if level(u, i)[1] == w]
    return candidates


def match_admin_name(urls: Iterable[Mapping[str, Any]], name: str) -> list[Mapping[str, Any]]:
    """When ``match_url_name`` finds nothing: an admin URL whose app label static mode
    could not read exactly (``<app_label>_<model>_<action>``) — the same model name, action
    and namespaces, whatever the label. Only an unambiguous answer (one model) counts."""
    parts = name.strip().split(":")
    leaf = parts[-1]
    candidates: list[dict[str, Any]] = []
    for u in urls:
        info = u.get("admin")
        if not isinstance(info, Mapping) or not info.get("model_name"):
            continue
        if leaf.endswith(f"_{info['model_name']}_{info.get('action')}"):
            candidates.append({**u, "name": leaf})  # the leaf as written: namespaces decide
    found = match_url_name(candidates, name)
    if len({str((m.get("admin") or {}).get("model")) for m in found}) != 1:
        return []
    return [{**m, "name": m["full_name"].rpartition(":")[2]} for m in found]


def find_url_name(urls: Iterable[Mapping[str, Any]], name: str) -> list[Mapping[str, Any]]:
    """``match_url_name``, else ``match_admin_name``."""
    urls = list(urls)
    return match_url_name(urls, name) or match_admin_name(urls, name)


def template_name_for(path: str, template_dirs: Iterable[str]) -> str | None:
    """The template name of the file ``path``: its path relative to the first template
    folder that holds it, with ``/`` separators."""
    p = os.path.normcase(os.path.normpath(path))
    for d in template_dirs:
        base = os.path.normcase(os.path.normpath(d))
        if p.startswith(base.rstrip("\\/") + os.sep):
            rel = os.path.normpath(path)[len(base.rstrip("\\/")) + 1 :]
            return rel.replace("\\", "/")
    return None
