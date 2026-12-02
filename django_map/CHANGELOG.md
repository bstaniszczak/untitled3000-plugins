# Changelog — Django Map (`django_map`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `django_map/vX.Y.Z`.

## [Unreleased]

## [0.2.0] - 2026-12-02

### Security

- Live mode ran `django.setup()` -- importing the project's settings, apps and models --
  automatically as soon as a Python or template file was opened, and only the editor's own
  check (0.6.0) kept an untrusted folder out; editors 0.4 and 0.5 ran it for any folder.
  Now the plugin starts live mode only when `ctx.is_trusted` says the folder is trusted;
  without it (an older editor) or in an untrusted folder it reads the project statically
  (`ast`, nothing of the project runs) and says why. Trusting the folder switches to live
  mode.
- `django_map.settings_module`, `django_map.manage_dir` and `django_map.allow_database` are
  now `"scope": "machine"`: a folder's `.untitled/project.json` cannot choose them while it
  is untrusted (it could switch the database block of live mode off).

## [0.1.0] - 2026-12-01

The first version. Needs Untitled 3000 0.4.0 (plugin API 1.2).

### Added

- A **live** backend in the project's own Python (`env: "project"`: this machine, WSL or the
  project's Docker container): `django.setup()` once, with a time limit
  (`django_map.setup_timeout`), the settings module from `django_map.settings_module`, else
  `manage.py`, else the environment. **No database access**: a connection the project's code
  opens while it is read fails (`django_map.allow_database` lets it), and only
  **Django: Check Applied Migrations** reads the `django_migrations` table (read only).
- A **static** backend (the editor's Python, `ast` only) when the live one cannot start —
  no project Python, a settings import error, a hang: URL confs (`path()` / `re_path()` /
  `include()`, `app_name`, `i18n_patterns`), templates of `DIRS` and the project's apps,
  models and migrations from their source; the panes and hovers say "static mode" and why,
  and so does the status bar when F12 finds nothing there ("Django: no URL pattern named
  'x' — static mode: no project Python (.venv)").
- Static mode knows the **admin's URL names**: for every mounted site (`admin.site`, a
  custom `AdminSite` with its `name`, an `AdminConfig.default_site`) its own pages and
  `<app_label>_<model_name>_changelist` / `_add` / `_change` / `_delete` / `_history` of
  every model registered on it (`@admin.register`, `site.register(…)`). F12 on
  `reverse("admin:shop_order_changelist")` opens the `ModelAdmin` class, the hover says
  "admin changelist of `shop.Order` → `OrderAdmin`", and the URLs pane lists them with an
  `admin` tag. A package in `INSTALLED_APPS` takes the label of its `apps.py` `AppConfig`.
- **Go to Definition** (F12) and **hover** on URL names — `reverse()`, `reverse_lazy()`,
  `redirect()`, `resolve_url()`, `{% url %}`, Jinja's `url()` — to the view (decorators
  unwrapped, `as_view()` → the class), and on template names — `render()`,
  `TemplateResponse`, `get_template()`, `select_template()`, `template_name`,
  `{% extends %}`, `{% include %}` — to the template file found by the configured loaders.
- The **Django URLs** pane: every URL pattern (nested includes, namespaces, i18n prefixes)
  with its route, name and view; filter, group by namespace or app, click to open the view.
- **Django: Show Model Diagram** (Mermaid ER diagram per app: fields, foreign keys,
  one-to-one, many-to-many, through models) and **Django: Show Migration Graph**
  (dependencies, squashed migrations, applied state after a check) in the **Django
  Diagram** pane; click a model or migration to open it. Mermaid 12.4.0 is vendored
  (`web/vendor/mermaid/`, MIT) and runs under the editor's page CSP (no `eval`, no network).
- **Django: Views Using This Template**, **Django: Template of This View**,
  **Django: Go to URL…**, **Django: Refresh** (also after a save of a project `.py` file,
  `django_map.refresh_on_save`), **Django: Toggle URLs Pane**, **Django: Toggle Diagram
  Pane**.
- The project is read again by itself (the live backend restarted, debounced, without
  status messages) when a `django_map.*` setting changes or `.untitled/project.json` is
  saved — a new `"python"` or `django_map.settings_module` takes effect without
  **Django: Refresh**; turning `django_map.static_only` on or off switches the backend.
  A live backend left running by a failed start is restarted too, so a fixed settings
  module is set up in a fresh process.
- Paths of a backend in WSL map through the distribution's share; in Docker, files in the
  project folder map by themselves, others through `django_map.path_mappings`.

[0.2.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/django_map/v0.2.0
[0.1.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/django_map/v0.1.0
