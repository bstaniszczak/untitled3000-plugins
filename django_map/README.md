# Django Map (`django_map`)

A map of a **Django** project inside [Untitled 3000](https://github.com/mstaniszczak/untitled3000):
go to definition and hover for URL names and template names, a pane with every URL
pattern, model and migration diagrams, the views that use a template.

Needs **Untitled 3000 0.4.0** (plugin API 1.2: plugin backends, web panes, hover and
definition providers).

## Install

**Plugins: Install from URL…** with

```
https://github.com/mstaniszczak/untitled3000-plugins#django_map
```

The plugin installs nothing: it uses the **project's own Python and Django** (below) and,
when that is not possible, the editor's own Python.

## How it reads the project

**Live mode** — the plugin starts a small backend process with the project's interpreter
(the editor's *project Python*: `.untitled/project.json` `"python"`, else `.venv` /
`venv` in the project; in a **WSL** project inside the distribution, in a **Docker**
project inside its container — see [WSL and Docker](#wsl-and-docker)). It calls
`django.setup()` once and asks Django itself: the URL resolver, the template loaders, the
app registry, the migration loader. What you see is what Django sees — `include()`s of any
shape, `i18n_patterns`, decorated views, third-party apps.

* **The settings module**: `django_map.settings_module` when set, else what `manage.py`
  sets (`os.environ.setdefault("DJANGO_SETTINGS_MODULE", "mysite.settings")`), else the
  backend's environment (`DJANGO_SETTINGS_MODULE`, e.g. set in a container).
* **`manage.py`**: in the project folder, else the first one up to two folders below it
  (`src/manage.py`); `django_map.manage_dir` names the folder. That folder goes first on
  `sys.path`, as `manage.py` does.
* **A time limit**: `django.setup()` must finish within `django_map.setup_timeout`
  seconds (30); a hang stops the process and the plugin switches to static mode.
* **Reading again**: Django cannot be set up twice in one process, so after you save a
  project `.py` file (`django_map.refresh_on_save`, debounced by
  `django_map.refresh_delay_ms`) the backend restarts and the project is read again —
  quick, and always the current code. The same happens by itself when a `django_map.*`
  setting changes or `.untitled/project.json` is saved (another `"python"`, another
  `django_map.settings_module`) — quietly: the status bar speaks only when the project is
  then read in static mode for a new reason. **Django: Refresh** (`django.refresh`) does the
  same by hand.

**No database access.** Reading the project never connects to a database: a connection
your project's own code opens while Django is set up (an `AppConfig.ready()` that queries,
a module that reads the database at import time) **fails**, and the plugin falls back to
static mode saying why. Set `django_map.allow_database` to `true` to let such projects
connect. The only command that reads the database is **Django: Check Applied Migrations**
(`django.check_applied_migrations`): it reads the `django_migrations` table through
Django's `MigrationRecorder` (`has_table` / `applied_migrations` — never a write; a
missing SQLite file is not created) of the database `django_map.database` (`default`).

**Trusted folders only.** Live mode **imports and runs the project's own code**
(`django.setup()` imports its settings, apps, models and URLconf), and the plugin does it by
itself when you open a Django file. So it starts only in a **trusted** folder (*Project:
Trust This Folder*, Untitled 3000 0.6.0 or newer); in any other folder, and in an editor
older than 0.6.0 (which has no trust), the plugin stays in static mode and says why. When
you trust the folder the project is read again in live mode. `django_map.settings_module`,
`django_map.manage_dir` and `django_map.allow_database` are `"scope": "machine"`: an
untrusted project's `.untitled/project.json` cannot set them (so it cannot, for example,
switch the database block off).

**Static mode** — when the live backend cannot start (no project Python, Django not
installed there, the settings fail to import, a hang, `django_map.static_only`, an
untrusted folder), the plugin
reads the project's **source** with Python's `ast`, in the editor's own Python — nothing of
the project runs:

* settings: top-level assignments of the settings module (and its `from .base import *`),
  `BASE_DIR` / `Path` / `os.path` expressions;
* URLs: `path()` / `re_path()` / `url()` / `include()` (module names, imported modules,
  local lists, `(patterns, app_name)` tuples), `app_name`, `namespace=`, `i18n_patterns`;
* templates in the `DIRS` of `TEMPLATES` and the `templates/` folders of the project's own
  apps (not of installed packages);
* models (fields, relations, abstract bases, proxies) and migrations of the project's own
  apps;
* the URL names the **admin** generates for every mounted site — `path("admin/",
  admin.site.urls)`, a custom `AdminSite` (`ops_site = OpsSite(name="ops")`, its namespace
  from `name=` or the class's `__init__`; an `AdminConfig.default_site`): the site's own
  pages (`admin:index`, `admin:login` …) and, for every model the project's code registers
  on it (`@admin.register(Model, …, site=…)`, `site.register(Model, ModelAdmin)`,
  `site.register([M1, M2])`), `admin:<app_label>_<model_name>_changelist` / `_add` /
  `_change` / `_delete` / `_history`. F12 goes to the `ModelAdmin` class (or the
  `register` call when there is none); the app label comes from the model's
  `Meta.app_label`, else the installed app (its `AppConfig.label`), else — a guess — the
  package of the model's module, and a name whose label differs from the guess still finds
  the model when only one model has that name. Registrations of third-party apps (e.g.
  `auth`'s `User`) and URLs a site or `ModelAdmin` adds in its own `get_urls()` are not read.

The URLs pane and the diagrams say **"static mode"** and the reason (the status bar says
it once too); hovers end with *static mode*. When F12 finds nothing in static mode, the
status bar says why — *Django: no URL pattern named 'x' — static mode: <reason>* (or the
template that is not found, a view outside the project's source). Things only Django knows
are missing there: views of third-party apps, the default template names of class-based
views, the applied migrations.

## Go to Definition and hover

**F12** (*LSP: Go to Definition*) and the hover tip work in Python files and HTML / Django /
Jinja templates, next to the language server's answers:

| At | Goes to |
|---|---|
| `reverse("blog:detail")`, `reverse_lazy(…)`, `redirect("blog:detail")`, `resolve_url(…)`, `reverse(viewname=…)` | the view: the function (decorators unwrapped) or the class of an `as_view()` |
| `{% url 'blog:detail' post.pk %}`, Jinja's `url('blog:detail')` | the view |
| `render(request, "blog/list.html")`, `render_to_string`, `TemplateResponse`, `get_template`, `select_template([…])`, `template_name = "…"`, `as_view(template_name="…")` | the template file the configured loaders find |
| `{% extends "base.html" %}`, `{% include "…" %}`, `{% import "…" %}`, `{% from "…" import … %}` | the template file |

Namespaces resolve like Django's `reverse`: `"blog:detail"` is the instance namespace
`blog` when there is one (an app's default instance), else every instance of the app
`blog`. The hover shows the route (`/blog/<int:pk>/`), the view, its decorators and where it
is; for a template, the file it resolves to — or that it was not found.

## The panes

* **Django URLs** — every URL pattern: route, name (`namespace:name`), view, decorators,
  `i18n` / `class` / `include` / `admin` tags (`admin`: a URL the admin generates). Filter by any word, group by namespace or app, click a
  row (or Enter) to open the view. ⟳ reads the project again. **Django: Toggle URLs Pane**
  (`django.toggle_urls_pane`) shows / hides it (also in the *View* menu).
* **Django Diagram** — the last model diagram or migration graph, drawn with
  [Mermaid](https://mermaid.js.org) 12.4.0 (vendored in `web/vendor/mermaid/`, MIT; no
  network, no `eval` — the editor's page CSP holds). Drag to move, Ctrl+wheel or the
  buttons to zoom, **click a model or a migration to open its file**. **Django: Toggle
  Diagram Pane** (`django.toggle_diagram_pane`) shows / hides it.

## Commands

| Command | |
|---|---|
| **Django: Show Model Diagram** (`django.show_model_diagram`) | pick an app: its models as an ER diagram — fields (PK / FK / UK, null), foreign keys, one-to-one, many-to-many (dotted with the through model), proxies; models of other apps they point to without fields. Projects with at most `django_map.diagram_max_models` models also offer *All apps*. Args: `{"app": "shop"}` |
| **Django: Show Migration Graph** (`django.show_migration_graph`) | pick an app: its migrations, an arrow from each dependency (other apps' in grey), squashed migrations dashed with what they replace; after a check, applied ones green, the others orange. Args: `{"app": "blog"}` |
| **Django: Check Applied Migrations** (`django.check_applied_migrations`) | live mode only: reads the applied migrations (the only database access, read only), says how many are not applied per app, then offers the migration graph (your apps with missing ones first) |
| **Django: Views Using This Template** (`django.views_using_template`) | in a template file (or with the caret on a template name): the views that render it — `render(…)`, `TemplateResponse`, `template_name`, `as_view(template_name=…)`, and in live mode the default names of class-based views (`blog/post_list.html` of a `ListView` of `Post`). Args: `{"name": "blog/list.html"}` |
| **Django: Template of This View** (`django.template_of_view`) | with the caret in a view (function or class): the template names its code mentions, else (live mode) the class's `template_name` / default name; opens the file |
| **Django: Go to URL…** (`django.go_to_url`) | pick a URL by name or route, open its view |
| **Django: Refresh** (`django.refresh`) | read the project again (restarts the live backend) |
| **Django: Toggle URLs Pane** (`django.toggle_urls_pane`), **Django: Toggle Diagram Pane** (`django.toggle_diagram_pane`) | show / hide the panes |

## Settings

In `settings.jsonc` under `"django_map"`, or for one project in `.untitled/project.json`
(`"settings": {"django_map": {…}}`):

For example a project whose `manage.py` and `.venv` are in `backend/` and whose `manage.py`
does not set `DJANGO_SETTINGS_MODULE` itself — the file `<project>/.untitled/project.json`:

```jsonc
{
  "python": "backend/.venv",               // the project's Python (a venv folder, relative to the project)
  "settings": {
    "django_map": {
      "settings_module": "mysite.settings.dev",  // what DJANGO_SETTINGS_MODULE would be
      "manage_dir": "backend"                    // optional: found by itself up to two levels down
    }
  }
}
```

Saving it in the editor re-reads the project (no *Django: Refresh* needed).

| Setting | Default | |
|---|---|---|
| `django_map.settings_module` | `""` | the `DJANGO_SETTINGS_MODULE` (e.g. `"mysite.settings.dev"`); empty: from `manage.py`, else the environment |
| `django_map.manage_dir` | `""` | the folder with `manage.py`, relative to the project folder; empty: found by itself |
| `django_map.static_only` | `false` | never start the project's Python: static mode only |
| `django_map.allow_database` | `false` | let the project's code connect to the database while Django is set up (see above) |
| `django_map.database` | `"default"` | the database **Django: Check Applied Migrations** reads |
| `django_map.setup_timeout` | `30` | seconds `django.setup()` may take before static mode is used |
| `django_map.request_timeout` | `20` | seconds one question to the backend may take |
| `django_map.refresh_on_save` | `true` | read the project again after a project `.py` file is saved |
| `django_map.refresh_delay_ms` | `1500` | wait this long after the last save |
| `django_map.path_mappings` | `{}` | Docker: container path prefixes → folders here (see below) |
| `django_map.diagram_max_models` | `60` | up to this many models, *All apps* is offered in the model diagram |

## WSL and Docker

The live backend runs where the project's Python is, through the editor's transports
(plugin API 1.2 backends): in a **WSL** project inside the distribution, in a project with
a **Docker** setup (`project.json` `"docker": {"service": …}` or a compose file) inside the
service's **running** container (*Docker: Up* first). Django reports paths as it sees them
there; the plugin maps them back:

* **The project folder** maps by itself — the backend's working folder is the project
  folder, wherever it is mounted (`/app/blog/views.py` → `<project>\blog\views.py`).
* **WSL**: any other Linux path too (Django's own files in the project's `.venv`), through
  the distribution's share (`\\wsl.localhost\<distro>\…`).
* **Docker**: files outside the project folder (Django's or another package's files in the
  image) have no copy on this machine; F12 to them does nothing, the hover shows the
  container path. If you have a copy, map it:
  `"django_map": {"path_mappings": {"/usr/local/lib/python3.12/site-packages": "D:/py-site"}}`
  (a relative target starts at the project folder).

Static mode always reads the files on this machine (for a WSL project through the share).

## Tests

`tests/django_map/` in this repository: the pure parts (reference detection, path mapping,
Mermaid text, static mode) with plain pytest, the editor side against fakes of plugin API
1.2, and the live backend with **real Django** (a dev dependency): the editor's own backend
runner started as a process against the test project `tests/django_map/fixture_project/`
(namespaces, nested includes, class-based and decorated views, `i18n_patterns`, templates
in app folders and `DIRS`, every relation kind, a squashed migration; SQLite only for the
applied-state test). `U3K_TEST_DJANGO_PYTHON=<python>` runs the backend with another
interpreter that has Django (CI: Python 3.12 + Django 6.1.3, on Windows and Linux).
`editor_tests/test_django_map_in_editor.py` runs the plugin inside the real editor (the
URLs pane, a Mermaid diagram rendered under the page CSP, F12 on a `reverse(…)`).

Mermaid is updated with `uv run python tools/bump_mermaid.py X.Y.Z` (npm tarball checked
against the registry's sha512, the build checked for `eval` / `new Function`).

## License

MIT, like the repository. Mermaid (`web/vendor/mermaid/`) is MIT — its `LICENSE` and
`THIRD_PARTY_NOTICES` are next to it.
