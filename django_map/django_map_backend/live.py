"""Live mode: the project's own Django, run by the editor in the **project's Python**
(``ctx.backend("main", env="project")`` — this machine, a WSL distribution or the project's
Docker container), spoken to with JSON-RPC (plugin API 1.2 backends).

``django.setup()`` happens once, in ``init``; Django cannot be set up twice, so the editor
restarts this process to read the project again (after a save of a project ``.py`` file).
**No database access**: introspection never connects — a connection the project's own code
opens while being imported fails (unless ``allow_database``); only
``applied_migrations`` reads the ``django_migrations`` table, and only when asked.

Paths in results are this process's (inside WSL / the container); ``root`` (``init``) is
its working folder — the project folder — so the editor can map them to its own.

Methods (params → result); errors of our own are ``server.Error`` with the codes below:

* ``init`` ``{manage_dir?, settings_module?, allow_database?}`` → ``{mode: "live", root,
  manage_dir, settings_module, settings_source ("setting" / "manage.py" / "environment"),
  django, python, apps: [{label, name, path}], template_dirs: [{dir, app}]}`` —
  ``django.setup()``; again with the same params: the same answer, other params:
  ``RESTART_NEEDED``.
* ``urls`` → ``{urls: [entry]}``, the resolver tree flattened; an entry is ``{route (the
  whole path, "/blog/<int:pk>/"), pattern (its own part), name, namespaces, app_names,
  namespace ("a:b"), full_name ("a:b:name"), view (dotted path; the class of an
  ``as_view()``), kind ("function" / "class" / "include"), decorators (as written above the
  view), file, line (1-based), app (label), i18n, regex, urlconf}``.
* ``reverse_target`` ``{name}`` → ``{name, matches: [entry]}`` (``ns:name``; each
  namespace may be the instance or the application namespace).
* ``template`` ``{name}`` → ``{name, path (None: not found), app, tried: [path]}`` — the
  configured loaders' sources, in order (no template is compiled).
* ``models`` ``{app?}`` → ``{apps: [{label, name, models: [{name, label, table, abstract,
  proxy, proxy_for, parents, managed, file, line, fields: [{name, type, pk, null, unique,
  relation: None | {kind ("fk" / "o2o" / "m2m"), to, through, auto_through,
  related_name}}]}]}]}``.
* ``migrations`` ``{app?}`` → ``{apps: [{label, local, migrations: [{app, name, file, line,
  initial, replaces: [[app, name]], parents: [[app, name]], applied: None}]}],
  applied_known: false}`` — from the files only (``MigrationLoader`` without a
  connection), squashed migrations and the ones they replace both listed.
* ``applied_migrations`` ``{database?}`` → ``{database, table_exists, applied: [[app,
  name]]}`` — **the only method that connects** (read only: ``MigrationRecorder``'s
  ``has_table`` / ``applied_migrations``; a missing SQLite file is not created).
* ``views_using_template`` ``{name}`` → ``{name, views: [{view, file, line, via}]}`` — the
  project's code (``render(…, "name")``, ``template_name = …``) and class-based views whose
  ``template_name`` or default name (``<app>/<model>_list.html`` …) it is.
* ``view_templates`` ``{rel, qualname}`` → ``{names}`` — the templates of the view
  ``qualname`` in the file ``rel`` (relative to ``root``): its ``template_name``, else
  the default name of a class-based view.
"""

from __future__ import annotations

import contextlib
import functools
import importlib
import inspect
import os
import sys
import threading
import traceback
from collections.abc import Iterator
from typing import Any

from . import common

NO_SETTINGS = 1101
SETUP_FAILED = 1102
NOT_READY = 1103
NO_DJANGO = 1104
DATABASE_BLOCKED = 1105
BAD_REQUEST = 1106
DATABASE_ERROR = 1107
RESTART_NEEDED = 1108

_db = threading.local()


class DatabaseBlocked(Exception):
    """The project's code opened a database connection while it was being introspected."""


@contextlib.contextmanager
def database_allowed() -> Iterator[None]:
    previous = getattr(_db, "allowed", False)
    _db.allowed = True
    try:
        yield
    finally:
        _db.allowed = previous


def guard_database() -> None:
    """Every connection attempt fails unless :func:`database_allowed` is active (in that
    thread)."""
    from django.db.backends.base import base as db_base

    cls = db_base.BaseDatabaseWrapper
    if getattr(cls.connect, "_django_map_guard", False):
        return
    original = cls.connect

    @functools.wraps(original)
    def connect(self: Any, *args: Any, **kwargs: Any) -> Any:
        if not getattr(_db, "allowed", False):
            raise DatabaseBlocked(
                f"the project opened the database {self.alias!r} while being read (django_map "
                "never connects; set django_map.allow_database to let it)"
            )
        return original(self, *args, **kwargs)

    connect._django_map_guard = True  # type: ignore[attr-defined]
    cls.connect = connect  # type: ignore[method-assign]


def _tail(text: str, lines: int = 12) -> str:
    return "\n".join(text.rstrip().splitlines()[-lines:])


def _route_text(route: str, regex: bool) -> str:
    return route.lstrip("^").rstrip("$") if regex else route


class LiveHandlers:
    def __init__(self, server: Any) -> None:
        self.server = server
        self.lock = threading.RLock()
        self.info: dict[str, Any] | None = None
        self.params: tuple[str, str, bool] | None = None
        self.root = os.getcwd()
        self._urls: list[dict[str, Any]] | None = None
        self._views: dict[str, Any] = {}
        self._sources: dict[str, str] = {}

    def _error(self, code: int, message: str, data: Any = None) -> Exception:
        return self.server.Error(code, message, data)

    def _ready(self) -> dict[str, Any]:
        if self.info is None:
            raise self._error(NOT_READY, "call init first")
        return self.info

    def _source(self, path: str | None) -> str:
        if not path:
            return ""
        if path not in self._sources:
            try:
                with open(path, encoding="utf-8") as f:
                    self._sources[path] = f.read()
            except (OSError, UnicodeDecodeError):
                self._sources[path] = ""
        return self._sources[path]

    # == init ====================================================================================
    def init(self, params: dict[str, Any]) -> dict[str, Any]:
        wanted = (
            str(params.get("manage_dir") or ""),
            str(params.get("settings_module") or ""),
            bool(params.get("allow_database")),
        )
        with self.lock:
            if self.info is not None:
                if wanted != self.params:
                    raise self._error(
                        RESTART_NEEDED, "Django is set up with other settings: restart"
                    )
                return self.info
            manage_dir = common.find_manage_dir(self.root, wanted[0])
            module, source = common.settings_module(wanted[1], manage_dir, os.environ)
            if manage_dir is None and not module:
                raise self._error(NO_SETTINGS, "not a Django project here (no manage.py)")
            if not module:
                raise self._error(NO_SETTINGS, "no DJANGO_SETTINGS_MODULE (manage.py, setting)")
            self._forget_plugin_dir()
            base = manage_dir or self.root
            if base not in sys.path:
                sys.path.insert(0, base)
            os.environ["DJANGO_SETTINGS_MODULE"] = module
            try:
                import django
            except ImportError as e:
                raise self._error(
                    NO_DJANGO, f"Django is not installed in this Python: {e}"
                ) from None
            if not wanted[2]:
                guard_database()
            try:
                django.setup()
            except DatabaseBlocked as e:
                raise self._error(DATABASE_BLOCKED, str(e), _tail(traceback.format_exc())) from None
            except BaseException as e:
                raise self._error(
                    SETUP_FAILED,
                    f"django.setup() failed: {type(e).__name__}: {e}",
                    _tail(traceback.format_exc()),
                ) from None
            from django.apps import apps

            self.info = {
                "mode": "live",
                "root": self.root,
                "manage_dir": base,
                "settings_module": module,
                "settings_source": source,
                "django": django.get_version(),
                "python": sys.version.split()[0],
                "apps": [
                    {"label": c.label, "name": c.name, "path": c.path}
                    for c in apps.get_app_configs()
                ],
                "template_dirs": self._template_dirs(),
            }
            self.params = wanted
            return self.info

    def _forget_plugin_dir(self) -> None:
        """The runner put the plugin's folder first on ``sys.path``; our package is
        imported already, so the folder goes — a project module named like a file of the
        plugin (``main``, ``refs`` …) must import as the project's."""
        plugin_dir = os.path.abspath(getattr(self.server, "plugin_dir", "") or "")
        if plugin_dir:
            sys.path[:] = [p for p in sys.path if os.path.abspath(p or os.curdir) != plugin_dir]

    # == URLs ====================================================================================
    def urls(self, params: Any = None) -> dict[str, Any]:
        self._ready()
        with self.lock:
            if self._urls is None:
                self._urls = self._read_urls()
            return {"urls": self._urls}

    def _read_urls(self) -> list[dict[str, Any]]:
        from django.conf import settings
        from django.urls import URLPattern, URLResolver, get_resolver
        from django.urls.resolvers import LocalePrefixPattern, RegexPattern
        from django.utils import translation

        out: list[dict[str, Any]] = []

        def walk(
            patterns: Any,
            prefix: str,
            namespaces: list[str],
            app_names: list[str],
            i18n: bool,
            urlconf: str,
        ) -> None:
            for p in patterns:
                if isinstance(p, URLResolver):
                    pat = p.pattern
                    inner_i18n = i18n
                    if isinstance(pat, LocalePrefixPattern):
                        with translation.override(settings.LANGUAGE_CODE):
                            seg = pat.language_prefix
                        inner_i18n = True
                    else:
                        seg = _route_text(str(pat), isinstance(pat, RegexPattern))
                    ns, app = p.namespace, p.app_name
                    nss = [*namespaces, ns] if ns else namespaces
                    apps_ = [*app_names, app or ns] if ns else app_names
                    name = p.urlconf_name if isinstance(p.urlconf_name, str) else urlconf
                    try:
                        children = p.url_patterns
                    except Exception as e:
                        out.append(
                            self._entry(
                                prefix + seg,
                                str(pat),
                                None,
                                nss,
                                apps_,
                                inner_i18n,
                                False,
                                f"(cannot import: {type(e).__name__}: {e})",
                                None,
                                name,
                            )
                        )
                        continue
                    walk(children, prefix + seg, nss, apps_, inner_i18n, name)
                elif isinstance(p, URLPattern):
                    pat = p.pattern
                    regex = isinstance(pat, RegexPattern)
                    seg = _route_text(str(pat), regex)
                    out.append(
                        self._entry(
                            prefix + seg,
                            str(pat),
                            p.name,
                            namespaces,
                            app_names,
                            i18n,
                            regex,
                            None,
                            p.callback,
                            urlconf,
                        )
                    )

        root = settings.ROOT_URLCONF
        walk(get_resolver().url_patterns, "/", [], [], False, str(root))
        return out

    def _entry(
        self,
        route: str,
        pattern: str,
        name: str | None,
        namespaces: list[str],
        app_names: list[str],
        i18n: bool,
        regex: bool,
        problem: str | None,
        callback: Any,
        urlconf: str,
    ) -> dict[str, Any]:
        view, kind, file, line, decorators, app = (problem or "", "include", None, None, [], "")
        if callback is not None:
            view, kind, file, line, decorators, app = self._view(callback)
        e = {
            "route": route,
            "pattern": pattern,
            "name": name,
            "namespaces": list(namespaces),
            "app_names": list(app_names),
            "namespace": ":".join(namespaces),
            "view": view,
            "kind": kind,
            "decorators": decorators,
            "file": file,
            "line": line,
            "app": app,
            "i18n": i18n,
            "regex": regex,
            "urlconf": urlconf,
        }
        e["full_name"] = common.full_name(e)
        return e

    def _view(self, callback: Any) -> tuple[str, str, str | None, int | None, list[str], str]:
        """``(dotted path, kind, file, line, decorators, app label)`` of a URL callback:
        decorators unwrapped (``__wrapped__``), an ``as_view()`` function → its class,
        ``functools.partial`` → its function, a bound method → its function."""
        target = callback
        wrapper_names: list[str] = []
        for _ in range(50):
            wrapped = getattr(target, "__wrapped__", None)
            if wrapped is None:
                break
            code = getattr(target, "__code__", None)
            if code is not None:
                qual = getattr(code, "co_qualname", code.co_name)
                wrapper_names.append(qual.split(".<locals>")[0])
            target = wrapped
        kind = "function"
        cls = getattr(target, "view_class", None)
        if cls is not None:
            target, kind = cls, "class"
        while isinstance(target, functools.partial):
            target = target.func
        target = getattr(target, "__func__", target)
        module = getattr(target, "__module__", None) or ""
        qualname = getattr(target, "__qualname__", None) or type(target).__qualname__
        dotted = f"{module}.{qualname}" if module else qualname
        self._views[dotted] = target
        file: str | None = None
        line: int | None = None
        with contextlib.suppress(TypeError, OSError):
            file = inspect.getsourcefile(target)
        source = self._source(file)
        if source:
            line = common.definitions(source).get(qualname)
        if file and line is None:
            with contextlib.suppress(TypeError, OSError):
                line = inspect.getsourcelines(target)[1]
        written = common.decorators(source, qualname) if source else []
        app = ""
        with contextlib.suppress(Exception):
            from django.apps import apps

            config = apps.get_containing_app_config(module)
            app = config.label if config is not None else ""
        return dotted, kind, file, line, written or wrapper_names, app

    def reverse_target(self, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or "")
        return {"name": name, "matches": common.match_url_name(self.urls()["urls"], name)}

    # == templates ===============================================================================
    def _template_dirs(self) -> list[dict[str, Any]]:
        from django.apps import apps
        from django.template import engines

        configs = [
            (os.path.normcase(os.path.abspath(c.path)), c.label) for c in apps.get_app_configs()
        ]
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for engine in engines.all():
            dirs: list[str] = []
            inner = getattr(engine, "engine", None)
            if inner is not None:  # DjangoTemplates
                for loader in inner.template_loaders:
                    with contextlib.suppress(Exception):
                        dirs += [str(d) for d in loader.get_dirs()]
            else:  # Jinja2 and others: a FileSystemLoader's search path
                loader = getattr(getattr(engine, "env", None), "loader", None)
                dirs += [str(d) for d in getattr(loader, "searchpath", []) or []]
            for d in dirs:
                full = os.path.abspath(d)
                if full in seen or not os.path.isdir(full):
                    continue
                seen.add(full)
                norm = os.path.normcase(full)
                app = next((label for p, label in configs if norm.startswith(p + os.sep)), None)
                out.append({"dir": full, "app": app})
        return out

    def template(self, params: dict[str, Any]) -> dict[str, Any]:
        self._ready()
        name = str(params.get("name") or "")
        from django.template import engines

        tried: list[str] = []
        for engine in engines.all():
            inner = getattr(engine, "engine", None)
            if inner is not None:
                for loader in inner.template_loaders:
                    try:
                        sources = list(loader.get_template_sources(name))
                    except Exception:
                        continue
                    for origin in sources:
                        path = str(origin.name)
                        tried.append(path)
                        if os.path.isfile(path):
                            return {
                                "name": name,
                                "path": path,
                                "app": self._app_of(path),
                                "tried": tried,
                            }
            else:
                env = getattr(engine, "env", None)
                loader = getattr(env, "loader", None)
                if loader is None:
                    continue
                try:
                    _src, filename, _up = loader.get_source(env, name)
                except Exception:
                    continue
                if filename and os.path.isfile(filename):
                    return {
                        "name": name,
                        "path": filename,
                        "app": self._app_of(filename),
                        "tried": tried,
                    }
        return {"name": name, "path": None, "app": None, "tried": tried}

    def _app_of(self, path: str) -> str | None:
        norm = os.path.normcase(os.path.abspath(path))
        for d in self._ready()["template_dirs"]:
            if norm.startswith(os.path.normcase(d["dir"]) + os.sep):
                return d["app"]
        return None

    # == models ==================================================================================
    def models(self, params: dict[str, Any]) -> dict[str, Any]:
        self._ready()
        only = params.get("app") or None
        from django.apps import apps

        out: list[dict[str, Any]] = []
        for config in apps.get_app_configs():
            if only and config.label != only:
                continue
            models = [self._model(m) for m in config.get_models()]
            if models:
                out.append({"label": config.label, "name": config.name, "models": models})
        return {"apps": out}

    def _model(self, model: Any) -> dict[str, Any]:
        meta = model._meta
        fields: list[dict[str, Any]] = []
        for f in [*meta.local_fields, *meta.local_many_to_many]:
            relation = None
            if f.is_relation and f.related_model is not None:
                kind = "m2m" if f.many_to_many else "o2o" if f.one_to_one else "fk"
                to: Any = f.related_model
                through: Any = getattr(f.remote_field, "through", None) if kind == "m2m" else None
                relation = {
                    "kind": kind,
                    "to": to._meta.label if hasattr(to, "_meta") else str(to),
                    "through": through._meta.label if hasattr(through, "_meta") else None,
                    "auto_through": bool(through._meta.auto_created)
                    if hasattr(through, "_meta")
                    else kind == "m2m",
                    "related_name": f.remote_field.related_name,
                }
            fields.append(
                {
                    "name": f.name,
                    "type": f.get_internal_type(),
                    "pk": bool(f.primary_key),
                    "null": bool(f.null),
                    "unique": bool(f.unique),
                    "relation": relation,
                }
            )
        file: str | None = None
        line: int | None = None
        with contextlib.suppress(TypeError, OSError):
            file = inspect.getsourcefile(model)
        source = self._source(file)
        if source:
            line = common.definitions(source).get(model.__qualname__)
        return {
            "name": model.__name__,
            "label": meta.label,
            "table": meta.db_table,
            "abstract": bool(meta.abstract),
            "proxy": bool(meta.proxy),
            "proxy_for": meta.concrete_model._meta.label if meta.proxy else None,
            "parents": [p._meta.label for p in meta.parents],
            "managed": bool(meta.managed),
            "file": file,
            "line": line,
            "fields": fields,
        }

    # == migrations ==============================================================================
    def migrations(self, params: dict[str, Any]) -> dict[str, Any]:
        self._ready()
        only = params.get("app") or None
        from django.apps import apps
        from django.db.migrations.loader import MigrationLoader

        loader = MigrationLoader(None, ignore_no_migrations=True, replace_migrations=False)
        graph: Any = loader.graph
        disk: dict[tuple[str, str], Any] = dict(loader.disk_migrations or {})
        by_app: dict[str, list[dict[str, Any]]] = {}
        for key in sorted(disk):
            app, name = key
            if only and app != only:
                continue
            migration = disk[key]
            node = graph.node_map.get(key)
            parents = sorted(p.key for p in node.parents) if node is not None else []
            module = sys.modules.get(type(migration).__module__)
            file = getattr(module, "__file__", None)
            line = None
            source = self._source(file)
            if source:
                line = common.definitions(source).get("Migration")
            by_app.setdefault(app, []).append(
                {
                    "app": app,
                    "name": name,
                    "file": file,
                    "line": line,
                    "initial": bool(getattr(migration, "initial", False)),
                    "replaces": [list(r) for r in getattr(migration, "replaces", []) or []],
                    "parents": [list(p) for p in parents],
                    "applied": None,
                }
            )
        root = os.path.normcase(self.root)
        out = []
        for app, items in by_app.items():
            local = False
            with contextlib.suppress(LookupError):
                path = os.path.normcase(os.path.abspath(apps.get_app_config(app).path))
                local = path.startswith(root + os.sep)
            out.append({"label": app, "local": local, "migrations": items})
        return {"apps": out, "applied_known": False}

    def applied_migrations(self, params: dict[str, Any]) -> dict[str, Any]:
        self._ready()
        alias = str(params.get("database") or "default")
        from django.db import connections
        from django.db.migrations.recorder import MigrationRecorder

        if alias not in connections:
            raise self._error(BAD_REQUEST, f"no database {alias!r} in DATABASES")
        databases: Any = connections.databases
        settings_dict = databases[alias]
        engine = str(settings_dict.get("ENGINE", ""))
        name = settings_dict.get("NAME")
        if (
            "sqlite" in engine
            and name
            and str(name) != ":memory:"
            and not os.path.isfile(str(name))
        ):
            return {"database": alias, "table_exists": False, "applied": [], "missing": str(name)}
        conn = connections[alias]
        try:
            with database_allowed():
                recorder = MigrationRecorder(conn)
                exists = recorder.has_table()
                applied = sorted(recorder.applied_migrations()) if exists else []
        except Exception as e:
            raise self._error(DATABASE_ERROR, f"{type(e).__name__}: {e}") from None
        finally:
            with contextlib.suppress(Exception):
                conn.close()
        return {"database": alias, "table_exists": exists, "applied": [list(k) for k in applied]}

    # == views and templates =====================================================================
    def views_using_template(self, params: dict[str, Any]) -> dict[str, Any]:
        self._ready()
        name = str(params.get("name") or "")
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()
        for path in common.python_files(self.root):
            if os.sep + "migrations" + os.sep in path:
                continue
            source = self._source(path)
            if name not in source:
                continue
            for ref in common.template_refs(source):
                if ref["name"] == name:
                    module = self._module_name(path)
                    view = f"{module}.{ref['scope']}" if ref["scope"] else module
                    out.append({"view": view, "file": path, "line": ref["line"], "via": ref["via"]})
                    seen.add((os.path.normcase(path), ref["line"]))
        for u in self.urls()["urls"]:
            if u["kind"] != "class":
                continue
            cls = self._views.get(u["view"])
            if cls is None:
                continue
            names, via = self._class_templates(cls)
            if name in names and u["file"] and u["line"]:
                key = (os.path.normcase(u["file"]), u["line"])
                if key not in seen and not any(o["view"] == u["view"] for o in out):
                    seen.add(key)
                    out.append(
                        {"view": u["view"], "file": u["file"], "line": u["line"], "via": via}
                    )
        return {"name": name, "views": out}

    @staticmethod
    def _class_templates(view_class: Any) -> tuple[list[str], str]:
        cls = view_class
        explicit = getattr(cls, "template_name", None)
        if isinstance(explicit, str) and explicit:
            return [explicit], "template_name"
        if isinstance(explicit, (list, tuple)) and explicit:
            return [str(n) for n in explicit], "template_name"
        suffix = getattr(cls, "template_name_suffix", None)
        model = getattr(cls, "model", None)
        if model is None:
            queryset = getattr(cls, "queryset", None)
            model = getattr(queryset, "model", None)
        meta = getattr(model, "_meta", None)
        if suffix is not None and meta is not None:
            return [f"{meta.app_label}/{meta.model_name}{suffix}.html"], "default name"
        return [], ""

    def _module_name(self, path: str) -> str:
        norm = os.path.normcase(os.path.abspath(path))
        for mod in list(sys.modules.values()):
            f = getattr(mod, "__file__", None)
            if f and os.path.normcase(os.path.abspath(f)) == norm:
                return mod.__name__
        best = ""
        for entry in sys.path:
            base = os.path.normcase(os.path.abspath(entry or os.curdir))
            if norm.startswith(base + os.sep) and len(base) > len(best):
                best = base
        if not best:
            return os.path.splitext(os.path.basename(path))[0]
        rel = os.path.abspath(path)[len(best) + 1 : -3].replace(os.sep, ".")
        return rel[: -len(".__init__")] if rel.endswith(".__init__") else rel

    def view_templates(self, params: dict[str, Any]) -> dict[str, Any]:
        self._ready()
        rel = str(params.get("rel") or "")
        qualname = str(params.get("qualname") or "")
        if not rel or not qualname:
            raise self._error(BAD_REQUEST, "rel and qualname are required")
        path = os.path.join(self.root, *rel.split("/"))
        try:
            obj: Any = importlib.import_module(self._module_name(path))
            for part in qualname.split("."):
                obj = getattr(obj, part)
        except Exception as e:
            return {"names": [], "problem": f"{type(e).__name__}: {e}"}
        if inspect.isclass(obj):
            names, via = self._class_templates(obj)
            return {"names": names, "via": via}
        return {"names": []}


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


def setup(server: Any) -> LiveHandlers:
    handlers = LiveHandlers(server)
    for name in METHODS:
        server.method(name)(getattr(handlers, name))
    return handlers
