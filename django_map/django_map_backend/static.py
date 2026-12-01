"""Static mode: a Django project read with ``ast`` only — nothing of the project is imported
or run. Used when the project's own Python cannot start the live backend (no project
Python, an import error in the settings, a ``django.setup()`` that hangs). Best effort:

* settings: the module's top-level assignments (and its ``from .base import *``), with the
  usual ``BASE_DIR`` / ``Path`` / ``os.path`` expressions evaluated;
* URLs: ``path()`` / ``re_path()`` / ``url()`` / ``include()`` (string modules, imported
  modules, local lists, ``(patterns, app_name)`` tuples), ``app_name``, ``i18n_patterns``;
  views found through the URL module's imports;
* templates: the ``DIRS`` of ``TEMPLATES`` and the ``templates/`` folders of the project's
  own apps (third-party apps are not looked at);
* models and migrations of the project's own apps, from their source;
* the URL names the **admin** generates for a mounted site (``path("admin/",
  admin.site.urls)``, a custom ``AdminSite``): the site's own pages and, for every model
  registered on it (``@admin.register``, ``site.register(…)``),
  ``<app_label>_<model_name>_changelist`` / ``_add`` / ``_change`` / ``_delete`` /
  ``_history`` — the view is the ``ModelAdmin`` class.

The JSON shapes are those of the live backend (``live.py``); everything is marked
``"static": true`` by the editor side. Standard library only, Python 3.10+.
"""

from __future__ import annotations

import ast
import os
from collections.abc import Callable, Container
from dataclasses import dataclass, field
from typing import Any

from . import common

# error codes shared with live.py
NO_SETTINGS = 1101
NOT_READY = 1103
BAD_REQUEST = 1106
LIVE_ONLY = 1109

PATH_CALLS = frozenset({"path", "re_path", "url"})
REGEX_CALLS = frozenset({"re_path", "url"})
RELATIONS = {"ForeignKey": "fk", "OneToOneField": "o2o", "ManyToManyField": "m2m"}
DEFAULT_LANGUAGE = "en-us"

# the admin: Django's default site, its ``register`` decorator, the URLs a site generates
DEFAULT_SITE = "django.contrib.admin.site"
DEFAULT_SITES = frozenset({DEFAULT_SITE, "django.contrib.admin.sites.site", "admin.site"})
ADMIN_REGISTER = frozenset(
    {"django.contrib.admin.register", "django.contrib.admin.decorators.register", "admin.register"}
)
SITE_VIEWS = (  # AdminSite.get_urls(): (name, route)
    ("index", ""),
    ("login", "login/"),
    ("logout", "logout/"),
    ("password_change", "password_change/"),
    ("password_change_done", "password_change/done/"),
    ("autocomplete", "autocomplete/"),
    ("jsi18n", "jsi18n/"),
    ("view_on_site", "r/<path:content_type_id>/<path:object_id>/"),
)
MODEL_VIEWS = (  # ModelAdmin.get_urls(): (action, route below <app_label>/<model_name>/)
    ("changelist", ""),
    ("add", "add/"),
    ("history", "<path:object_id>/history/"),
    ("delete", "<path:object_id>/delete/"),
    ("change", "<path:object_id>/change/"),
)


class Unknown(Exception):
    """An expression static mode cannot evaluate."""


# == settings ===================================================================================
class SettingsReader:
    """Evaluates a settings module's simple top-level assignments."""

    def __init__(self, module_file: Callable[[str], str | None]) -> None:
        self.module_file = module_file
        self.seen: set[str] = set()

    def read(self, module: str) -> dict[str, Any]:
        env: dict[str, Any] = {}
        self._module(module, env)
        return env

    def _module(self, module: str, env: dict[str, Any]) -> None:
        path = self.module_file(module)
        if path is None or path in self.seen:
            return
        self.seen.add(path)
        try:
            with open(path, encoding="utf-8") as f:
                tree = ast.parse(f.read())
        except (OSError, SyntaxError, ValueError, UnicodeDecodeError):
            return
        env["__file__"] = path
        package = module if path.endswith("__init__.py") else module.rpartition(".")[0]
        self._body(tree.body, env, package)
        env.pop("__file__", None)

    def _body(self, body: list[ast.stmt], env: dict[str, Any], package: str) -> None:
        for node in body:
            if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
                target = resolve_relative(package, node.module, node.level)
                if target:
                    saved = env.get("__file__")
                    self._module(target, env)
                    env["__file__"] = saved
            elif isinstance(node, ast.Assign):
                try:
                    value = evaluate(node.value, env)
                except Unknown:
                    continue
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        env[t.id] = value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                if isinstance(node.target, ast.Name):
                    try:
                        env[node.target.id] = evaluate(node.value, env)
                    except Unknown:
                        continue
            elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
                try:
                    current = env[node.target.id]
                    extra = evaluate(node.value, env)
                    if isinstance(node.op, ast.Add):
                        env[node.target.id] = _add(current, extra)
                except (Unknown, KeyError, TypeError):
                    continue
            elif isinstance(node, ast.If):
                self._body(node.body, env, package)  # DEBUG branches and alike: the first
            elif isinstance(node, ast.Try):
                self._body(node.body, env, package)


def _add(a: Any, b: Any) -> Any:
    if isinstance(a, tuple) and isinstance(b, (list, tuple)):
        return a + tuple(b)
    if isinstance(a, list) and isinstance(b, (list, tuple)):
        return a + list(b)
    if isinstance(a, str) and isinstance(b, str):
        return a + b
    raise Unknown


def evaluate(node: ast.AST, env: dict[str, Any]) -> Any:
    """A settings expression: literals, names, ``+``, ``Path(…)`` / ``/`` / ``.parent`` /
    ``.resolve()``, ``os.path.join`` / ``dirname`` / ``abspath``, ``str()``,
    ``os.environ.get(…, default)`` (the default). Paths are plain strings."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        items = [evaluate(e, env) for e in node.elts if not isinstance(e, ast.Starred)]
        return tuple(items) if isinstance(node, ast.Tuple) else items
    if isinstance(node, ast.Dict):
        out: dict[Any, Any] = {}
        for k, v in zip(node.keys, node.values, strict=True):
            if k is None:
                continue
            try:
                out[evaluate(k, env)] = evaluate(v, env)
            except Unknown:
                out[evaluate(k, env)] = None
        return out
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        if node.id in ("True", "False", "None"):
            return {"True": True, "False": False, "None": None}[node.id]
        raise Unknown(node.id)
    if isinstance(node, ast.BinOp):
        left, right = evaluate(node.left, env), evaluate(node.right, env)
        if isinstance(node.op, ast.Div) and isinstance(left, str) and isinstance(right, str):
            return os.path.normpath(os.path.join(left, right))
        if isinstance(node.op, ast.Add):
            return _add(left, right)
        raise Unknown("operator")
    if isinstance(node, ast.Attribute):
        if node.attr == "parent":
            return os.path.dirname(_path(evaluate(node.value, env)))
        raise Unknown(node.attr)
    if isinstance(node, ast.Call):
        return _call(node, env)
    if isinstance(node, ast.JoinedStr):
        raise Unknown("f-string")
    raise Unknown(type(node).__name__)


def _path(value: Any) -> str:
    if not isinstance(value, str):
        raise Unknown("not a path")
    return value


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return ""


def _call(node: ast.Call, env: dict[str, Any]) -> Any:
    name = _dotted(node.func)
    args = node.args
    if isinstance(node.func, ast.Attribute) and node.func.attr in ("resolve", "absolute"):
        return os.path.abspath(_path(evaluate(node.func.value, env)))
    if name in ("Path", "pathlib.Path", "PurePath", "os.path.join"):
        parts = [_path(evaluate(a, env)) for a in args]
        if not parts:
            raise Unknown("Path()")
        return os.path.normpath(os.path.join(*parts))
    if name in ("os.path.dirname",) and len(args) == 1:
        return os.path.dirname(_path(evaluate(args[0], env)))
    if name in ("os.path.abspath", "os.path.realpath", "str", "os.fspath") and len(args) == 1:
        value = evaluate(args[0], env)
        return os.path.abspath(value) if name.startswith("os.path") else value
    if name in ("os.environ.get", "os.getenv", "env", "env.str", "config"):
        default = next((kw.value for kw in node.keywords if kw.arg == "default"), None)
        if default is None and len(args) >= 2:
            default = args[1]
        if default is None:
            raise Unknown("no default")
        return evaluate(default, env)
    if name in ("list", "tuple") and len(args) == 1:
        value = evaluate(args[0], env)
        return list(value) if name == "list" else tuple(value)
    raise Unknown(name or "call")


def resolve_relative(package: str, module: str | None, level: int) -> str:
    """The absolute module of ``from <dots><module> import …`` inside ``package``."""
    if level == 0:
        return module or ""
    parts = package.split(".") if package else []
    if level > 1:
        parts = parts[: len(parts) - (level - 1)]
    base = ".".join(parts)
    if module:
        return f"{base}.{module}" if base else module
    return base


# == the project ================================================================================
@dataclass
class Imports:
    """What the names of a module refer to: ``modules`` (``views`` → ``blog.views``) and
    ``attrs`` (``index`` → ``("blog.views", "index")``)."""

    modules: dict[str, str] = field(default_factory=dict)
    attrs: dict[str, tuple[str, str]] = field(default_factory=dict)


def read_imports(tree: ast.Module, package: str) -> Imports:
    imp = Imports()
    for node in tree.body:
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    imp.modules[a.asname] = a.name
                else:
                    imp.modules[a.name.split(".")[0]] = a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            base = resolve_relative(package, node.module, node.level)
            for a in node.names:
                if a.name == "*":
                    continue
                imp.attrs[a.asname or a.name] = (base, a.name)
    return imp


def resolve_name(dotted: str, imports: Imports, module: str, local: Container[str]) -> str:
    """The full dotted path of a name as written in ``module``: through its imports, or
    ``module.name`` for a name of the module itself (``local``); else as written."""
    head, _, rest = dotted.partition(".")
    tail = f".{rest}" if rest else ""
    if head in imports.attrs:
        mod, attr = imports.attrs[head]
        return f"{mod}.{attr}{tail}"
    if head in imports.modules:
        target = imports.modules[head]
        return dotted if dotted.startswith(target + ".") else target + tail
    if head in local:
        return f"{module}.{dotted}"
    return dotted


def assigned_names(tree: ast.Module) -> set[str]:
    """The names a module assigns at the top level."""
    out: set[str] = set()
    for node in tree.body:
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
            if isinstance(node, ast.AnnAssign)
            else []
        )
        out.update(t.id for t in targets if isinstance(t, ast.Name))
    return out


def _class_at(tree: ast.Module | None, line: int | None) -> ast.ClassDef | None:
    if tree is None or line is None:
        return None
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.lineno == line:
            return node
    return None


def _class_attrs(node: ast.ClassDef) -> dict[str, Any]:
    """The constant class attributes (``name = "x"``) of a class body."""
    return {
        t.id: common.const(n.value)
        for n in node.body
        if isinstance(n, ast.Assign)
        for t in n.targets
        if isinstance(t, ast.Name)
    }


def _skipped_for_admin(path: str) -> bool:
    """Tests and migrations register nothing on the project's admin."""
    parts = path.replace("\\", "/").split("/")
    name = parts[-1]
    return (
        "migrations" in parts[:-1]
        or "tests" in parts[:-1]
        or name.startswith("test_")
        or name in ("tests.py", "conftest.py")
    )


@dataclass
class Scope:
    """The names of one module: its imports, what it defines or assigns at the top level,
    the modules it star-imports."""

    module: str
    imports: Imports
    local: set[str]
    stars: list[str]

    def resolve(self, dotted: str) -> str:
        return resolve_name(dotted, self.imports, self.module, self.local)


@dataclass(frozen=True)
class AdminSite:
    """A mounted admin site: ``key`` = the dotted path of the site object, ``namespace`` =
    its ``name`` (the URL instance namespace), ``cls`` = its class (None: Django's own)."""

    key: str
    namespace: str
    cls: str | None = None
    file: str | None = None
    line: int | None = None


@dataclass(frozen=True)
class Registration:
    """A model registered on an admin site (``site`` = the dotted path of the site
    expression). ``exact``: the app label is known (``Meta.app_label``, ``INSTALLED_APPS``),
    not guessed from the module. ``file`` / ``line``: the ``ModelAdmin`` class, else the
    ``register`` call."""

    site: str
    model: str
    app_label: str
    exact: bool
    model_admin: str | None
    file: str
    line: int


class StaticProject:
    def __init__(self, root: str, manage_dir: str, settings_module: str, source: str) -> None:
        self.root = os.path.abspath(root)
        self.manage_dir = os.path.abspath(manage_dir)
        self.settings_module = settings_module
        self.settings_source = source
        self._trees: dict[str, tuple[float, ast.Module | None, str]] = {}
        self._no_admin: dict[str, float] = {}  # files without "register" (their mtime)
        self._registrations_cache: list[Registration] | None = None  # during urls()
        self._apps: list[dict[str, Any]] | None = None
        self.default_site_class: str | None = None  # an AdminConfig's default_site
        self.settings = SettingsReader(self.module_file).read(settings_module)
        self.language = str(self.settings.get("LANGUAGE_CODE") or DEFAULT_LANGUAGE)

    # -- files and modules ----------------------------------------------------------------------
    def module_file(self, module: str) -> str | None:
        if not module:
            return None
        rel = module.replace(".", os.sep)
        for base in dict.fromkeys([self.manage_dir, self.root, os.path.join(self.root, "src")]):
            for cand in (os.path.join(base, rel + ".py"), os.path.join(base, rel, "__init__.py")):
                if os.path.isfile(cand):
                    return cand
        return None

    def module_of(self, path: str) -> str:
        """The dotted module of a project file (relative to the folder of manage.py)."""
        for base in (self.manage_dir, self.root):
            rel = os.path.relpath(path, base)
            if not rel.startswith(".."):
                parts = rel[:-3].replace(os.sep, "/").split("/")
                if parts[-1] == "__init__":
                    parts.pop()
                return ".".join(parts)
        return os.path.splitext(os.path.basename(path))[0]

    def tree(self, path: str) -> tuple[ast.Module | None, str]:
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return None, ""
        cached = self._trees.get(path)
        if cached is not None and cached[0] == mtime:
            return cached[1], cached[2]
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
            tree: ast.Module | None = ast.parse(text)
        except (OSError, SyntaxError, ValueError, UnicodeDecodeError):
            tree, text = None, ""
        self._trees[path] = (mtime, tree, text)
        return tree, text

    def locate(self, dotted: str) -> tuple[str | None, int | None]:
        """File and line (1-based) of a dotted path ``pkg.module.Class.method``."""
        parts = dotted.split(".")
        for i in range(len(parts) - 1, 0, -1):
            path = self.module_file(".".join(parts[:i]))
            if path is None:
                continue
            _tree, text = self.tree(path)
            line = common.definitions(text).get(".".join(parts[i:]))
            if line is not None:
                return path, line
            # re-exported by the module (from .views import index): follow its import
            tree, _ = self.tree(path)
            if tree is not None:
                package = (
                    ".".join(parts[:i])
                    if path.endswith("__init__.py")
                    else ".".join(parts[: i - 1])
                )
                imp = read_imports(tree, package)
                if parts[i] in imp.attrs:
                    mod, attr = imp.attrs[parts[i]]
                    return self.locate(".".join([mod, attr, *parts[i + 1 :]]))
            return path, None
        path = self.module_file(dotted)
        return (path, 1) if path else (None, None)

    # -- apps -----------------------------------------------------------------------------------
    def apps(self) -> list[dict[str, Any]]:
        if self._apps is not None:
            return self._apps
        out: list[dict[str, Any]] = []
        for entry in self.settings.get("INSTALLED_APPS") or []:
            if not isinstance(entry, str):
                continue
            name, label = self._app_name(entry)
            path = self.module_file(name)
            out.append(
                {
                    "label": label,
                    "name": name,
                    "path": os.path.dirname(path) if path else None,
                }
            )
        self._apps = out
        return out

    def _app_name(self, entry: str) -> tuple[str, str]:
        """``(package, label)`` of an INSTALLED_APPS entry (a package or an AppConfig)."""
        module, _, cls = entry.rpartition(".")
        if module and cls[:1].isupper():
            path = self.module_file(module)
            if path is not None:
                tree, _ = self.tree(path)
                for node in tree.body if tree else []:
                    if isinstance(node, ast.ClassDef) and node.name == cls:
                        attrs = _class_attrs(node)
                        if isinstance(attrs.get("default_site"), str):
                            self.default_site_class = str(attrs["default_site"])
                        bases = {_dotted(b).rpartition(".")[2] for b in node.bases}
                        if not attrs.get("name") and bases & {"AdminConfig", "SimpleAdminConfig"}:
                            attrs["name"] = "django.contrib.admin"  # inherited from Django's
                        name = attrs.get("name") or module.rpartition(".")[0]
                        label = attrs.get("label") or str(name).rpartition(".")[2]
                        return str(name), str(label)
            pkg = module.rpartition(".")[0] if module.endswith(".apps") else module
            return pkg, pkg.rpartition(".")[2]
        # a package: Django uses the AppConfig of its apps.py (the only one, or default = True)
        label = entry.rpartition(".")[2]
        path = self.module_file(f"{entry}.apps")
        tree = self.tree(path)[0] if path is not None else None
        configs = [
            _class_attrs(node)
            for node in (tree.body if tree is not None else [])
            if isinstance(node, ast.ClassDef)
            and any(_dotted(b).rpartition(".")[2] == "AppConfig" for b in node.bases)
        ]
        chosen = [c for c in configs if c.get("default") is True] or configs
        if len(chosen) == 1 and isinstance(chosen[0].get("label"), str):
            label = str(chosen[0]["label"])
        return entry, label

    def local_apps(self) -> list[dict[str, Any]]:
        return [a for a in self.apps() if a["path"]]

    def app_of(self, dotted: str) -> str:
        best = ("", "")
        for a in self.apps():
            n = a["name"]
            if (dotted == n or dotted.startswith(n + ".")) and len(n) > len(best[0]):
                best = (n, a["label"])
        return best[1]

    # -- templates ------------------------------------------------------------------------------
    def template_dirs(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        app_dirs = False
        for engine in self.settings.get("TEMPLATES") or []:
            if not isinstance(engine, dict):
                continue
            for d in engine.get("DIRS") or []:
                if isinstance(d, str):
                    full = d if os.path.isabs(d) else os.path.join(self.manage_dir, d)
                    out.append({"dir": os.path.normpath(full), "app": None})
            app_dirs = app_dirs or bool(engine.get("APP_DIRS"))
        if app_dirs or not out:
            for a in self.local_apps():
                d = os.path.join(a["path"], "templates")
                if os.path.isdir(d):
                    out.append({"dir": d, "app": a["label"]})
        return out

    def template(self, name: str) -> dict[str, Any]:
        tried: list[str] = []
        for d in self.template_dirs():
            path = os.path.join(d["dir"], *name.split("/"))
            tried.append(path)
            if os.path.isfile(path):
                return {"name": name, "path": path, "app": d["app"], "tried": tried}
        return {"name": name, "path": None, "app": None, "tried": tried}

    # -- URLs -----------------------------------------------------------------------------------
    def urls(self) -> list[dict[str, Any]]:
        conf = self.settings.get("ROOT_URLCONF")
        if not isinstance(conf, str):
            return []
        out: list[dict[str, Any]] = []
        self._registrations_cache = None  # the admin registrations: read again, once
        try:
            self._urlconf(conf, "/", [], [], False, out, set())
        finally:
            self._registrations_cache = None
        return out

    def _urlconf(
        self,
        module: str,
        prefix: str,
        namespaces: list[str],
        app_names: list[str],
        i18n: bool,
        out: list[dict[str, Any]],
        seen: set[str],
    ) -> str | None:
        """Adds the module's patterns to ``out``; returns its ``app_name``."""
        path = self.module_file(module)
        if path is None or module in seen:
            return None
        tree, _ = self.tree(path)
        if tree is None:
            return None
        package = module if path.endswith("__init__.py") else module.rpartition(".")[0]
        ctx = _UrlModule(self, module, path, tree, read_imports(tree, package))
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "app_name" for t in node.targets)
                and isinstance(common.const(node.value), str)
            ):
                ctx.app_name = str(common.const(node.value))
        for node in tree.body:
            targets: list[ast.expr] = []
            value: ast.expr | None = None
            if isinstance(node, ast.Assign):
                targets, value = list(node.targets), node.value
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                targets, value = [node.target], node.value
            if value is None:
                continue
            for t in targets:
                if isinstance(t, ast.Name):
                    if t.id == "urlpatterns":
                        ctx.patterns(
                            value, prefix, namespaces, app_names, i18n, out, seen | {module}
                        )
                    else:
                        ctx.lists[t.id] = value
        return ctx.app_name

    # -- the admin ------------------------------------------------------------------------------
    def scope(self, path: str) -> Scope | None:
        tree, _ = self.tree(path)
        if tree is None:
            return None
        module = self.module_of(path)
        package = module if path.endswith("__init__.py") else module.rpartition(".")[0]
        local = assigned_names(tree)
        stars: list[str] = []
        for node in tree.body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                local.add(node.name)
            elif isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
                stars.append(resolve_relative(package, node.module, node.level))
        return Scope(module, read_imports(tree, package), local, stars)

    def admin_site(self, key: str, depth: int = 0) -> AdminSite:
        """The site object at ``key`` (``ops_site = OpsSite(name="ops")``): its namespace —
        ``name=``, else the default of its class's ``__init__`` / a ``name`` class
        attribute, else ``"admin"`` like Django."""
        if key == DEFAULT_SITE:
            self.apps()  # reads the default_site of an AdminConfig in INSTALLED_APPS
            cls = self.default_site_class
            file, line = self.locate(cls) if cls else (None, None)
            if file is None or line is None:
                return AdminSite(key, "admin", cls)
            return AdminSite(key, self._site_class_name(file, line) or "admin", cls, file, line)
        module, _, var = key.rpartition(".")
        path = self.module_file(module) if module else None
        scope = self.scope(path) if path is not None else None
        tree = self.tree(path)[0] if path is not None else None
        if scope is None or tree is None:
            return AdminSite(key, "admin")
        for node in tree.body:
            if not (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and any(isinstance(t, ast.Name) and t.id == var for t in node.targets)
            ):
                continue
            call = node.value
            kw = {k.arg: k.value for k in call.keywords if k.arg}
            name = common.const(kw.get("name")) or (
                common.const(call.args[0]) if call.args else None
            )
            cls = scope.resolve(_dotted(call.func)) or None
            file, line = self.locate(cls) if cls and "." in cls else (None, None)
            if line is None:
                file = None
            if not isinstance(name, str) or not name:
                name = self._site_class_name(file, line) or "admin"
            return AdminSite(key, name, cls, file, line)
        if depth < 5 and var in scope.imports.attrs:  # re-exported: follow the import
            mod, attr = scope.imports.attrs[var]
            return self.admin_site(f"{mod}.{attr}", depth + 1)
        return AdminSite(key, "admin")

    def _site_class_name(self, file: str | None, line: int | None) -> str | None:
        node = _class_at(self.tree(file)[0], line) if file else None
        if node is None:
            return None
        for stmt in node.body:
            if isinstance(stmt, ast.FunctionDef) and stmt.name == "__init__":
                a = stmt.args
                pairs = list(zip(a.args[len(a.args) - len(a.defaults) :], a.defaults, strict=True))
                pairs += [(k, d) for k, d in zip(a.kwonlyargs, a.kw_defaults, strict=True) if d]
                for arg, default in pairs:
                    if arg.arg == "name" and isinstance(common.const(default), str):
                        return str(common.const(default))
        name = _class_attrs(node).get("name")
        return name if isinstance(name, str) and name else None

    def admin_registrations(self) -> list[Registration]:
        """Every model the project's own code registers on an admin site."""
        out: list[Registration] = []
        for path in common.python_files(self.root):
            if _skipped_for_admin(os.path.relpath(path, self.root)):
                continue
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if self._no_admin.get(path) == mtime:
                continue
            cached = self._trees.get(path)
            if cached is not None and cached[0] == mtime:
                text = cached[2]
            else:
                try:
                    with open(path, encoding="utf-8") as f:
                        text = f.read()
                except (OSError, UnicodeDecodeError):
                    continue
            if "register" not in text:
                self._no_admin[path] = mtime
                continue
            out += self._registrations(path)
        return out

    def _registrations(self, path: str) -> list[Registration]:
        tree, _ = self.tree(path)
        scope = self.scope(path)
        if tree is None or scope is None:
            return []
        out: list[Registration] = []
        decorators: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for d in node.decorator_list:
                    if not isinstance(d, ast.Call):
                        continue
                    decorators.add(id(d))
                    if scope.resolve(_dotted(d.func)) not in ADMIN_REGISTER:
                        continue
                    kw = {k.arg: k.value for k in d.keywords if k.arg}
                    site = self._site_key(kw.get("site"), scope)
                    if site is None:
                        continue
                    admin = f"{scope.module}.{node.name}"
                    for m in d.args:
                        out += self._registered(m, scope, site, admin, path, node.lineno)
        for node in ast.walk(tree):
            if (
                not isinstance(node, ast.Call)
                or id(node) in decorators
                or not isinstance(node.func, ast.Attribute)
                or node.func.attr != "register"
            ):
                continue
            site = self._site_key(node.func.value, scope)
            if site is None:
                continue
            kw = {k.arg: k.value for k in node.keywords if k.arg}
            models = node.args[0] if node.args else kw.get("model_or_iterable")
            admin_node = node.args[1] if len(node.args) > 1 else kw.get("admin_class")
            admin: str | None = None
            file, line = path, node.lineno
            if admin_node is not None and _dotted(admin_node):
                admin = scope.resolve(_dotted(admin_node))
                where = self.locate(admin) if "." in admin else (None, None)
                if where[0] is not None and where[1] is not None:
                    file, line = where[0], where[1]
            items = models.elts if isinstance(models, (ast.List, ast.Tuple)) else [models]
            for m in items:
                if m is not None:
                    out += self._registered(m, scope, site, admin, file, line)
        return out

    @staticmethod
    def _site_key(node: ast.AST | None, scope: Scope) -> str | None:
        """The dotted path of a site expression (None = the default site)."""
        if node is None:
            return DEFAULT_SITE
        dotted = _dotted(node)
        if not dotted:
            return None
        key = scope.resolve(dotted)
        return DEFAULT_SITE if key in DEFAULT_SITES or dotted == "admin.site" else key

    def _registered(
        self,
        node: ast.AST,
        scope: Scope,
        site: str,
        admin: str | None,
        file: str,
        line: int,
    ) -> list[Registration]:
        dotted = _dotted(node)
        if not dotted:
            return []
        name = dotted.rpartition(".")[2]
        full = scope.resolve(dotted)
        where: tuple[str | None, int | None] = (None, None)
        if "." in full:
            where = self.locate(full)
        if where[1] is None:
            for star in scope.stars:  # from .models import *
                found = self.locate(f"{star}.{name}")
                if found[1] is not None:
                    where = found
                    break
        label, exact = self._model_label(where[0], where[1], full, scope)
        return [Registration(site, name, label, exact, admin, file, line)]

    def _model_label(
        self, file: str | None, line: int | None, full: str, scope: Scope
    ) -> tuple[str, bool]:
        """``(app label, exact)`` of a model: its ``Meta.app_label``, else the installed app
        its module belongs to, else (a guess) the package that holds the module."""
        node = _class_at(self.tree(file)[0], line) if file else None
        for stmt in node.body if node is not None else []:
            if isinstance(stmt, ast.ClassDef) and stmt.name == "Meta":
                label = _class_attrs(stmt).get("app_label")
                if isinstance(label, str) and label:
                    return label, True
        module = self.module_of(file) if file else full.rpartition(".")[0]
        label = self.app_of(module) if module else ""
        if label:
            return label, True
        for candidate in (module, scope.module):
            parts = candidate.split(".")[:-1]
            while parts and parts[-1] == "models":
                parts.pop()
            if parts:
                return parts[-1], False
        return self.app_of(scope.module) or scope.module.rpartition(".")[2], False

    def admin_urls(
        self,
        site: AdminSite,
        prefix: str,
        namespaces: list[str],
        app_names: list[str],
        i18n: bool,
        urlconf: str,
        urlconf_file: str,
        urlconf_line: int,
    ) -> list[dict[str, Any]]:
        """The URLs a mounted site generates (like ``AdminSite.get_urls()``): its own pages,
        five per registered model, ``app_list``. Each is marked ``"kind": "admin"`` with an
        ``"admin"`` dict (site, action, model …)."""
        if self._registrations_cache is None:
            self._registrations_cache = self.admin_registrations()
        leaf = site.key.rpartition(".")[2]
        regs = [
            r
            for r in self._registrations_cache
            if r.site == site.key or r.site.rpartition(".")[2] == leaf
        ]
        ns = [*namespaces, site.namespace]
        apps = [*app_names, "admin"]
        out: list[dict[str, Any]] = []

        def add(
            route: str,
            name: str,
            view: str,
            file: str | None,
            line: int | None,
            app: str,
            info: dict[str, Any],
            regex: bool = False,
        ) -> None:
            e: dict[str, Any] = {
                "route": prefix + _route_text(route, regex),
                "pattern": route,
                "name": name,
                "namespaces": list(ns),
                "app_names": list(apps),
                "view": view,
                "kind": "admin",
                "decorators": [],
                "file": file,
                "line": line,
                "app": app,
                "i18n": i18n,
                "regex": regex,
                "urlconf": urlconf,
                "urlconf_file": urlconf_file,
                "urlconf_line": urlconf_line,
                "admin": {"site": site.namespace, "site_class": site.cls, **info},
            }
            _finish(e)
            out.append(e)

        site_view = site.cls or "django.contrib.admin.AdminSite"
        site_file, site_line = (site.file, site.line) if site.file else (urlconf_file, urlconf_line)
        for name, route in SITE_VIEWS:
            add(route, name, site_view, site_file, site_line, "admin", {"action": name})
        seen: set[tuple[str, str]] = set()
        labels: list[str] = []
        for r in regs:
            model_name = r.model.lower()
            if (r.app_label, model_name) in seen:
                continue  # registered twice: Django refuses the second
            seen.add((r.app_label, model_name))
            if r.app_label not in labels:
                labels.append(r.app_label)
            info = {
                "model": f"{r.app_label}.{r.model}",
                "model_name": model_name,
                "app_label": r.app_label,
                "model_admin": r.model_admin,
                "exact": r.exact,
            }
            for action, sub in MODEL_VIEWS:
                add(
                    f"{r.app_label}/{model_name}/{sub}",
                    f"{r.app_label}_{model_name}_{action}",
                    r.model_admin or "django.contrib.admin.ModelAdmin",
                    r.file,
                    r.line,
                    r.app_label,
                    {**info, "action": action},
                )
        if labels:
            add(
                "^(?P<app_label>" + "|".join(labels) + ")/$",
                "app_list",
                site_view,
                site_file,
                site_line,
                "admin",
                {"action": "app_list"},
                regex=True,
            )
        return out

    # -- models ---------------------------------------------------------------------------------
    def model_files(self, app: dict[str, Any]) -> list[str]:
        base = app["path"]
        files = [os.path.join(base, "models.py")]
        pkg = os.path.join(base, "models")
        if os.path.isdir(pkg):
            files += [os.path.join(pkg, f) for f in sorted(os.listdir(pkg)) if f.endswith(".py")]
        return [f for f in files if os.path.isfile(f)]

    def models(self, only: str | None = None) -> list[dict[str, Any]]:
        auth_user = str(self.settings.get("AUTH_USER_MODEL") or "auth.User")
        auto_field = str(self.settings.get("DEFAULT_AUTO_FIELD") or "BigAutoField").rpartition(".")[
            2
        ]
        classes: dict[str, tuple[dict[str, Any], ast.ClassDef, str]] = {}
        for app in self.local_apps():
            for path in self.model_files(app):
                tree, _ = self.tree(path)
                for node in tree.body if tree else []:
                    if isinstance(node, ast.ClassDef):
                        classes[f"{app['label']}.{node.name}"] = (app, node, path)
        by_name: dict[str, str] = {}
        for label in classes:
            by_name.setdefault(label.rpartition(".")[2], label)

        def is_model(label: str, depth: int = 0) -> bool:
            _app, node, _p = classes[label]
            for b in node.bases:
                d = _dotted(b)
                if d in ("models.Model", "Model", "django.db.models.Model"):
                    return True
                other = by_name.get(d.rpartition(".")[2])
                if other and other != label and depth < 10 and is_model(other, depth + 1):
                    return True
            return False

        out_apps: dict[str, dict[str, Any]] = {}
        parsed: dict[str, dict[str, Any]] = {}
        for label, (app, node, path) in classes.items():
            if not is_model(label):
                continue
            parsed[label] = self._model(label, app, node, path, by_name, auth_user)
        for label, m in parsed.items():
            app, node, _ = classes[label]
            inherited: list[dict[str, Any]] = []
            for b in node.bases:
                base = by_name.get(_dotted(b).rpartition(".")[2])
                if base in parsed and parsed[base]["abstract"]:
                    inherited += [f for f in parsed[base]["fields"] if not f.get("implicit")]
            names = {f["name"] for f in m["fields"]}
            m["fields"] = [f for f in inherited if f["name"] not in names] + m["fields"]
            if not m["abstract"] and not m["proxy"] and not any(f["pk"] for f in m["fields"]):
                m["fields"].insert(
                    0,
                    {
                        "name": "id",
                        "type": auto_field,
                        "pk": True,
                        "null": False,
                        "unique": True,
                        "relation": None,
                        "implicit": True,
                    },
                )
            if only and app["label"] != only:
                continue
            out_apps.setdefault(
                app["label"], {"label": app["label"], "name": app["name"], "models": []}
            )["models"].append(m)
        return list(out_apps.values())

    def _model(
        self,
        label: str,
        app: dict[str, Any],
        node: ast.ClassDef,
        path: str,
        by_name: dict[str, str],
        auth_user: str,
    ) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        fields: list[dict[str, Any]] = []
        for stmt in node.body:
            if isinstance(stmt, ast.ClassDef) and stmt.name == "Meta":
                for s in stmt.body:
                    if isinstance(s, ast.Assign):
                        for t in s.targets:
                            if isinstance(t, ast.Name):
                                meta[t.id] = common.const(s.value)
            target: ast.expr | None = None
            value: ast.expr | None = None
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                target, value = stmt.targets[0], stmt.value
            elif isinstance(stmt, ast.AnnAssign):
                target, value = stmt.target, stmt.value
            if not isinstance(target, ast.Name) or not isinstance(value, ast.Call):
                continue
            ftype = common.call_name(value.func)
            if not (ftype.endswith("Field") or ftype in RELATIONS or ftype.endswith("Key")):
                continue
            kw = {k.arg: k.value for k in value.keywords if k.arg}
            relation = None
            if ftype in RELATIONS:
                to_node = kw.get("to") or (value.args[0] if value.args else None)
                to = self._target(to_node, app["label"], label, by_name, auth_user)
                through = kw.get("through")
                relation = {
                    "kind": RELATIONS[ftype],
                    "to": to,
                    "through": self._target(through, app["label"], label, by_name, auth_user)
                    if through is not None
                    else None,
                    "auto_through": through is None,
                    "related_name": common.const(kw.get("related_name")),
                }
            fields.append(
                {
                    "name": target.id,
                    "type": ftype,
                    "pk": common.const(kw.get("primary_key")) is True,
                    "null": common.const(kw.get("null")) is True,
                    "unique": common.const(kw.get("unique")) is True or ftype == "OneToOneField",
                    "relation": relation,
                    "line": stmt.lineno,
                }
            )
        model_name = label.rpartition(".")[2]
        return {
            "name": model_name,
            "label": label,
            "table": str(meta.get("db_table") or f"{app['label']}_{model_name.lower()}"),
            "abstract": meta.get("abstract") is True,
            "proxy": meta.get("proxy") is True,
            "managed": meta.get("managed") is not False,
            "file": path,
            "line": node.lineno,
            "fields": fields,
        }

    @staticmethod
    def _target(
        node: ast.AST | None, app: str, me: str, by_name: dict[str, str], auth_user: str
    ) -> str:
        if node is None:
            return "?"
        value = common.const(node)
        if isinstance(value, str):
            if value == "self":
                return me
            if "." in value:
                return value
            return by_name.get(value, f"{app}.{value}")
        dotted = _dotted(node)
        if dotted.endswith("AUTH_USER_MODEL"):
            return auth_user
        if dotted:
            leaf = dotted.rpartition(".")[2]
            return by_name.get(leaf, f"{app}.{leaf}")
        return "?"

    # -- migrations -----------------------------------------------------------------------------
    def migrations(self, only: str | None = None) -> list[dict[str, Any]]:
        apps = self.local_apps()
        found: dict[str, list[dict[str, Any]]] = {}
        for app in apps:
            folder = os.path.join(app["path"], "migrations")
            if not os.path.isdir(folder):
                continue
            items: list[dict[str, Any]] = []
            for f in sorted(os.listdir(folder)):
                if not f.endswith(".py") or f.startswith("__"):
                    continue
                items.append(self._migration(app["label"], os.path.join(folder, f)))
            found[app["label"]] = items
        auth_user = str(self.settings.get("AUTH_USER_MODEL") or "auth.User")
        for items in found.values():
            for m in items:
                parents = []
                for dep_app, dep in m.pop("deps"):
                    if dep_app == "__setting__":
                        dep_app, dep = auth_user.partition(".")[0], "__first__"
                    if dep in ("__first__", "__latest__") and found.get(dep_app):
                        names = [x["name"] for x in found[dep_app] if not x["replaces"]]
                        if names:
                            dep = names[0] if dep == "__first__" else names[-1]
                    parents.append([dep_app, dep])
                m["parents"] = parents
        return [
            {"label": label, "migrations": items}
            for label, items in found.items()
            if not only or label == only
        ]

    def _migration(self, app: str, path: str) -> dict[str, Any]:
        tree, _ = self.tree(path)
        deps: list[tuple[str, str]] = []
        replaces: list[list[str]] = []
        initial = False
        line = 1
        for node in tree.body if tree else []:
            if not (isinstance(node, ast.ClassDef) and node.name == "Migration"):
                continue
            line = node.lineno
            for stmt in node.body:
                if not isinstance(stmt, ast.Assign):
                    continue
                names = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
                if "initial" in names:
                    initial = common.const(stmt.value) is True
                if "dependencies" in names or "replaces" in names:
                    items = stmt.value.elts if isinstance(stmt.value, (ast.List, ast.Tuple)) else []
                    pairs: list[tuple[str, str]] = []
                    for e in items:
                        if isinstance(e, (ast.Tuple, ast.List)) and len(e.elts) == 2:
                            a, b = common.const(e.elts[0]), common.const(e.elts[1])
                            if isinstance(a, str) and isinstance(b, str):
                                pairs.append((a, b))
                        elif isinstance(e, ast.Call) and common.call_name(e.func) == (
                            "swappable_dependency"
                        ):
                            pairs.append(("__setting__", "AUTH_USER_MODEL"))
                    if "dependencies" in names:
                        deps = pairs
                    else:
                        replaces = [list(p) for p in pairs]
        return {
            "app": app,
            "name": os.path.basename(path)[:-3],
            "file": path,
            "line": line,
            "initial": initial,
            "replaces": replaces,
            "deps": deps,
            "applied": None,
        }

    # -- templates used by views ----------------------------------------------------------------
    def views_using_template(self, name: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for path in common.python_files(self.root):
            if os.sep + "migrations" + os.sep in path:
                continue
            tree, text = self.tree(path)
            if tree is None or name not in text:
                continue
            for ref in common.template_refs(text):
                if ref["name"] == name:
                    module = self.module_of(path)
                    view = f"{module}.{ref['scope']}" if ref["scope"] else module
                    out.append({"view": view, "file": path, "line": ref["line"], "via": ref["via"]})
        return out


class _UrlModule:
    """One URL module being read: its imports, ``app_name`` and local pattern lists."""

    def __init__(
        self, project: StaticProject, module: str, path: str, tree: ast.Module, imports: Imports
    ) -> None:
        self.project = project
        self.module = module
        self.path = path
        self.imports = imports
        self.app_name: str | None = None
        self.lists: dict[str, ast.expr] = {}
        self.local = common.definitions(project.tree(path)[1])
        self.assigned = assigned_names(tree)

    def patterns(
        self,
        node: ast.expr,
        prefix: str,
        namespaces: list[str],
        app_names: list[str],
        i18n: bool,
        out: list[dict[str, Any]],
        seen: set[str],
    ) -> None:
        if isinstance(node, (ast.List, ast.Tuple)):
            for e in node.elts:
                self.element(e, prefix, namespaces, app_names, i18n, out, seen)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            self.patterns(node.left, prefix, namespaces, app_names, i18n, out, seen)
            self.patterns(node.right, prefix, namespaces, app_names, i18n, out, seen)
        elif isinstance(node, ast.Call) and common.call_name(node.func) == "i18n_patterns":
            lang = self.project.language
            default = next(
                (k.value for k in node.keywords if k.arg == "prefix_default_language"), None
            )
            p = prefix if common.const(default) is False else f"{prefix}{lang}/"
            for e in node.args:
                self.element(e, p, namespaces, app_names, True, out, seen)
        elif isinstance(node, ast.Name) and node.id in self.lists:
            value = self.lists.pop(node.id)  # once: a list that names itself stops here
            try:
                self.patterns(value, prefix, namespaces, app_names, i18n, out, seen)
            finally:
                self.lists[node.id] = value

    def element(
        self,
        e: ast.expr,
        prefix: str,
        namespaces: list[str],
        app_names: list[str],
        i18n: bool,
        out: list[dict[str, Any]],
        seen: set[str],
    ) -> None:
        if isinstance(e, ast.Starred):
            self.patterns(e.value, prefix, namespaces, app_names, i18n, out, seen)
            return
        if not isinstance(e, ast.Call):
            return
        fn = common.call_name(e.func)
        if fn not in PATH_CALLS:
            if fn == "i18n_patterns":
                self.patterns(e, prefix, namespaces, app_names, i18n, out, seen)
            return
        route_value = common.const(e.args[0]) if e.args else None
        kw = {k.arg: k.value for k in e.keywords if k.arg}
        if route_value is None and "route" in kw:
            route_value = common.const(kw["route"])
        route = str(route_value) if isinstance(route_value, str) else "?"
        regex = fn in REGEX_CALLS
        shown = _route_text(route, regex)
        view = kw.get("view") or (e.args[1] if len(e.args) > 1 else None)
        name_node = kw.get("name") or (e.args[3] if len(e.args) > 3 else None)
        name = common.const(name_node)
        if isinstance(view, ast.Call) and common.call_name(view.func) == "include":
            self.include(view, prefix + shown, namespaces, app_names, i18n, out, seen, e.lineno)
            return
        site = self.site_of(view, mounted=True)
        if site is not None:
            self.admin(
                site, prefix + shown, route, namespaces, app_names, i18n, regex, e.lineno, out
            )
            return
        dotted, kind = self.view_path(view)
        file, line = self.project.locate(dotted) if dotted else (None, None)
        out.append(
            self.entry(
                prefix + shown,
                route,
                name if isinstance(name, str) else None,
                namespaces,
                app_names,
                i18n,
                regex,
                e.lineno,
                dotted,
                kind,
                file,
                line,
            )
        )

    def include(
        self,
        call: ast.Call,
        prefix: str,
        namespaces: list[str],
        app_names: list[str],
        i18n: bool,
        out: list[dict[str, Any]],
        seen: set[str],
        lineno: int,
    ) -> None:
        arg = call.args[0] if call.args else None
        kw = {k.arg: k.value for k in call.keywords if k.arg}
        arg = kw.get("arg", arg)
        namespace = common.const(kw.get("namespace")) or (
            common.const(call.args[1]) if len(call.args) > 1 else None
        )
        app_name: str | None = None
        if isinstance(arg, ast.Tuple) and len(arg.elts) == 2:
            app_name = common.const(arg.elts[1])
            arg = arg.elts[0]
        site = self.site_of(arg, mounted=False)
        if site is not None:
            self.admin(site, prefix, "", namespaces, app_names, i18n, False, lineno, out)
            return
        module: str | None = None
        local: ast.expr | None = None
        value = common.const(arg)
        if isinstance(value, str):
            module = value
        elif isinstance(arg, (ast.List, ast.Tuple)):
            local = arg
        elif isinstance(arg, ast.Name):
            if arg.id in self.lists:
                local = ast.Name(id=arg.id, ctx=ast.Load())
            elif arg.id in self.imports.modules:
                module = self.imports.modules[arg.id]
            elif arg.id in self.imports.attrs:
                module = ".".join(self.imports.attrs[arg.id])
        elif isinstance(arg, ast.Attribute):
            base = self.view_path(arg)[0]
            module = base or None
        if module is not None:
            # the included module's app_name counts when the tuple form did not give one
            sub: list[dict[str, Any]] = []
            child_app = self.project._urlconf(module, prefix, [], [], i18n, sub, seen)
            app_name = app_name or child_app
            ns = namespace or app_name
            for s in sub:
                if ns:
                    s["namespaces"] = [*namespaces, str(ns), *s["namespaces"]]
                    s["app_names"] = [*app_names, str(app_name or ns), *s["app_names"]]
                else:
                    s["namespaces"] = [*namespaces, *s["namespaces"]]
                    s["app_names"] = [*app_names, *s["app_names"]]
                _finish(s)
            out.extend(sub)
            return
        if local is not None:
            ns = namespace or app_name
            ns_list = [*namespaces, str(ns)] if ns else namespaces
            app_list = [*app_names, str(app_name or ns)] if ns else app_names
            self.patterns(local, prefix, ns_list, app_list, i18n, out, seen)

    def site_of(self, node: ast.AST | None, *, mounted: bool) -> AdminSite | None:
        """The admin site of ``<site>.urls``. ``mounted``: the view of a ``path()`` (only a
        site's ``urls`` fits there); in ``include()`` only what looks like a site counts (not
        a REST framework router's ``urls``)."""
        if not (isinstance(node, ast.Attribute) and node.attr == "urls"):
            return None
        dotted = _dotted(node.value)
        if not dotted:
            return None
        key = resolve_name(dotted, self.imports, self.module, {*self.local, *self.assigned})
        if key in DEFAULT_SITES or dotted == "admin.site":
            key = DEFAULT_SITE
        site = self.project.admin_site(key)
        if mounted or key == DEFAULT_SITE or dotted.endswith("site"):
            return site
        return site if site.cls is not None and site.cls.endswith("Site") else None

    def admin(
        self,
        site: AdminSite,
        route: str,
        pattern: str,
        namespaces: list[str],
        app_names: list[str],
        i18n: bool,
        regex: bool,
        lineno: int,
        out: list[dict[str, Any]],
    ) -> None:
        """A mounted admin site: its include entry, then the URLs it generates."""
        view = "django.contrib.admin.site.urls" if site.key == DEFAULT_SITE else f"{site.key}.urls"
        out.append(
            self.entry(
                route,
                pattern,
                None,
                namespaces,
                app_names,
                i18n,
                regex,
                lineno,
                view,
                "include",
                None,
                None,
            )
        )
        out.extend(
            self.project.admin_urls(
                site, route, namespaces, app_names, i18n, self.module, self.path, lineno
            )
        )

    def view_path(self, view: ast.AST | None) -> tuple[str, str]:
        """The dotted path of a view expression and its kind (function / class)."""
        if view is None:
            return "", "unknown"
        kind = "function"
        if (
            isinstance(view, ast.Call)
            and isinstance(view.func, ast.Attribute)
            and view.func.attr == "as_view"
        ):
            view, kind = view.func.value, "class"
        dotted = _dotted(view)
        if not dotted:
            return "", "unknown"
        return resolve_name(dotted, self.imports, self.module, self.local), kind

    def entry(
        self,
        route: str,
        pattern: str,
        name: str | None,
        namespaces: list[str],
        app_names: list[str],
        i18n: bool,
        regex: bool,
        lineno: int,
        view: str,
        kind: str,
        file: str | None,
        line: int | None,
    ) -> dict[str, Any]:
        e = {
            "route": route,
            "pattern": pattern,
            "name": name,
            "namespaces": list(namespaces),
            "app_names": list(app_names),
            "view": view,
            "kind": kind,
            "decorators": [],
            "file": file,
            "line": line,
            "app": self.project.app_of(view) if view else "",
            "i18n": i18n,
            "regex": regex,
            "urlconf": self.module,
            "urlconf_file": self.path,
            "urlconf_line": lineno,
        }
        _finish(e)
        return e


def _finish(e: dict[str, Any]) -> None:
    e["namespace"] = ":".join(e["namespaces"])
    e["full_name"] = common.full_name(e)


def _route_text(route: str, regex: bool) -> str:
    """A route as shown in the URL list: a regex without ``^`` / ``$``."""
    if not regex:
        return route
    return route.lstrip("^").rstrip("$")


# == the server ==================================================================================
class StaticHandlers:
    def __init__(self, server: Any) -> None:
        self.server = server
        self.project: StaticProject | None = None

    def _error(self, code: int, message: str) -> Exception:
        return self.server.Error(code, message)

    def _ready(self) -> StaticProject:
        if self.project is None:
            raise self._error(NOT_READY, "call init first")
        return self.project

    def init(self, params: dict[str, Any]) -> dict[str, Any]:
        root = str(params.get("root") or os.getcwd())
        manage_dir = common.find_manage_dir(root, str(params.get("manage_dir") or ""))
        module, source = common.settings_module(
            str(params.get("settings_module") or ""), manage_dir, {}
        )
        if module is None or manage_dir is None:
            what = "no manage.py" if manage_dir is None else "no DJANGO_SETTINGS_MODULE"
            raise self._error(NO_SETTINGS, f"not a Django project here ({what})")
        project = StaticProject(root, manage_dir, module, source)
        if project.module_file(module) is None:
            raise self._error(NO_SETTINGS, f"settings module {module!r} not found")
        self.project = project
        return {
            "mode": "static",
            "root": project.root,
            "manage_dir": project.manage_dir,
            "settings_module": module,
            "settings_source": source,
            "django": None,
            "python": None,
            "apps": project.apps(),
            "template_dirs": project.template_dirs(),
        }

    def urls(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"urls": self._ready().urls()}

    def reverse_target(self, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or "")
        return {"name": name, "matches": common.find_url_name(self._ready().urls(), name)}

    def template(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._ready().template(str(params.get("name") or ""))

    def models(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"apps": self._ready().models(params.get("app") or None)}

    def migrations(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"apps": self._ready().migrations(params.get("app") or None), "applied_known": False}

    def applied_migrations(self, params: dict[str, Any]) -> dict[str, Any]:
        raise self._error(LIVE_ONLY, "reading the applied migrations needs the project's Django")

    def views_using_template(self, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or "")
        return {"name": name, "views": self._ready().views_using_template(name)}

    def view_templates(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"names": []}  # static: the names written in the view (the editor reads those)


METHODS = (
    "init",
    "urls",
    "reverse_target",
    "template",
    "models",
    "migrations",
    "applied_migrations",
    "views_using_template",
    "view_templates",
)


def setup(server: Any) -> StaticHandlers:
    handlers = StaticHandlers(server)
    for name in METHODS:
        server.method(name)(getattr(handlers, name))
    return handlers
