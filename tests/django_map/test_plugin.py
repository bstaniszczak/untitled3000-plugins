"""The editor side against API fakes: static mode when the project's Python cannot start,
go to definition and hovers for URL and template names, the URLs pane, diagrams, the
applied migrations, refreshing after a save. The static backend runs its real handlers in
this process; the live one is scripted here (``test_live_plugin.py`` runs the real one)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from untitled3000 import api
from untitled3000.api.backend import START_FAILED

from django_map import main as plugin

from .fakes_dj import DjContext, DjWindow, FakeView, ScriptedBackend


def start(
    project: Path, settings: dict[str, Any] | None = None, live: Any = None
) -> tuple[DjContext, DjWindow, plugin.DjangoMap]:
    window = DjWindow(project)
    if live is None:
        live = ScriptedBackend()
        live.answers["init"] = api.BackendError(START_FAILED, "no project Python (.venv)")
    ctx = DjContext(window, settings, live=live)
    plugin.activate(ctx)
    assert plugin.PLUGIN is not None
    return ctx, window, plugin.PLUGIN


def at(text: str, needle: str, offset: int = 1) -> int:
    return text.index(needle) + offset


def view_of(project: Path, rel: str, *, syntax: str = "python") -> FakeView:
    path = project / rel
    return FakeView(path.read_text(encoding="utf-8"), path=path, syntax=syntax)


def test_static_mode_when_the_project_python_cannot_start(project: Path) -> None:
    ctx, window, dj = start(project)
    view = window.add(view_of(project, "blog/views.py"))
    ctx.events.emit(api.Event("view_activated", view=view, path=view.path))
    ctx.run_all()
    p = dj.project()
    assert p is not None and p.mode == "static"
    assert p.reason == "no project Python (.venv)"
    assert window.statuses[-1] == "Django: static mode — no project Python (.venv)"
    assert ("main", "project") in ctx.backend_calls and ("static", "plugin") in ctx.backend_calls


def test_go_to_the_view_of_a_url_name(project: Path) -> None:
    ctx, _window, _dj = start(project)
    view = view_of(project, "blog/views.py")
    text = view.text()
    pos = at(text, '"blog:api:post"', 3)
    locations = ctx.resolve(ctx.definitions[0](view, pos))
    assert [(loc.path, loc.line, loc.title) for loc in locations] == [
        (project / "blog" / "views.py", 34, "blog:api:post → blog.views.api_post")
    ]
    # redirect("blog:post-list") → the class-based view
    pos = at(text, '"blog:post-list"')
    [loc] = ctx.resolve(ctx.definitions[0](view, pos))
    assert (loc.path.name, loc.line) == ("views.py", 15)


def test_go_to_a_template(project: Path) -> None:
    ctx, _window, _dj = start(project)
    view = view_of(project, "blog/views.py")
    pos = at(view.text(), '"blog/archive.html"')
    [loc] = ctx.resolve(ctx.definitions[0](view, pos))
    assert loc.path == project / "blog" / "templates" / "blog" / "archive.html"
    assert loc.line == 0
    # {% extends "base.html" %} in a template → the project's templates/ folder
    html = view_of(project, "blog/templates/blog/post_list.html", syntax="html")
    [loc] = ctx.resolve(ctx.definitions[0](html, at(html.text(), '"base.html"')))
    assert loc.path == project / "templates" / "base.html"
    # {% url 'blog:post-detail' post.pk %} → the view
    [loc] = ctx.resolve(ctx.definitions[0](html, at(html.text(), "'blog:post-detail'")))
    assert loc.path == project / "blog" / "views.py" and loc.line == 19


def test_nothing_outside_a_reference(project: Path) -> None:
    ctx, _window, _dj = start(project)
    view = view_of(project, "blog/views.py")
    assert ctx.definitions[0](view, at(view.text(), "JsonResponse(")) is None
    assert ctx.hovers[0](view, at(view.text(), "def home")) is None
    assert ctx.live.methods() == []  # nothing started for that


def test_hovers_say_static_mode(project: Path) -> None:
    ctx, _window, _dj = start(project)
    view = view_of(project, "blog/views.py")
    hover = ctx.resolve(ctx.hovers[0](view, at(view.text(), '"blog:api:post"', 4)))
    assert isinstance(hover, api.Hover)
    assert hover.markdown.startswith("**URL `blog:api:post`** → `/blog/api/posts/(?P<pk>[0-9]+)/`")
    assert "view: `blog.views.api_post`" in hover.markdown
    assert "blog/views.py:35" in hover.markdown
    assert hover.markdown.endswith(plugin.present.STATIC_NOTE)
    text = view.text()
    assert hover.region == api.Region(text.index("blog:api:post"), text.index("blog:api:post") + 13)
    hover = ctx.resolve(ctx.hovers[0](view, at(view.text(), '"blog/archive.html"')))
    assert "**Template `blog/archive.html`** → `blog/templates/blog/archive.html` (app blog)" in (
        hover.markdown
    )
    missing = FakeView('reverse("nope")', syntax="python")
    hover = ctx.resolve(ctx.hovers[0](missing, 10))
    assert hover.markdown.startswith("**URL `nope`**: no URL pattern has this name")


def test_not_a_django_project(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text('reverse("x")\n', encoding="utf-8")
    ctx, _window, dj = start(tmp_path)
    view = FakeView('reverse("x")\n', path=tmp_path / "app.py")
    assert ctx.resolve(ctx.definitions[0](view, 10)) == []
    p = dj.project()
    assert p is not None and p.mode == "none" and "no manage.py" in p.reason
    assert ctx.live.methods() == [] and ctx.static.methods() == []  # nothing was started
    assert ctx.definitions[0](view, 10) is None  # known now: not even a coroutine


def test_live_init_timeout_stops_the_backend_and_falls_back(project: Path) -> None:
    live = ScriptedBackend()
    live.hang.add("init")
    ctx, window, dj = start(project, {"setup_timeout": 2}, live=live)
    window.add(view_of(project, "blog/views.py"))
    dj.warm_up()
    ctx.run_all()
    p = dj.project()
    assert p is not None and p.mode == "static"
    assert p.reason == "Django did not start within 2 s"
    assert live.stopped == 1


def test_live_mode_uses_the_live_backend_and_maps_paths(project: Path) -> None:
    live = ScriptedBackend()
    remote = "/srv/app"
    live.answers["init"] = {"mode": "live", "root": remote, "django": "6.1.3", "apps": []}
    live.answers["urls"] = {
        "urls": [
            {
                "route": "/x/",
                "name": "x",
                "namespaces": [],
                "app_names": [],
                "full_name": "x",
                "view": "app.views.x",
                "kind": "function",
                "file": "/srv/app/app/views.py",
                "line": 7,
            },
            {
                "route": "/y/",
                "name": "y",
                "namespaces": [],
                "app_names": [],
                "full_name": "y",
                "view": "lib.y",
                "kind": "function",
                "file": "/usr/lib/python3/lib.py",
                "line": 3,
            },
        ]
    }
    ctx, _window, _dj = start(project, live=live)
    view = FakeView('reverse("x")\nreverse("y")\n', path=project / "a.py")
    [loc] = ctx.resolve(ctx.definitions[0](view, 10))
    assert (loc.path, loc.line) == (project / "app" / "views.py", 6)
    assert ctx.resolve(ctx.definitions[0](view, 23)) == []  # inside the container only
    assert ctx.static.methods() == []
    assert live.methods() == ["init", "urls"]  # the URL list is asked once
    hover = ctx.resolve(ctx.hovers[0](view, 10))
    assert "app/views.py:7" in hover.markdown and "static" not in hover.markdown


def test_the_urls_pane(project: Path) -> None:
    ctx, window, _dj = start(project)
    pane = ctx.panes["urls"]
    pane.send({"kind": "ready"})
    assert pane.posted[-1] == {"kind": "loading"}
    ctx.run_all()
    msg = pane.of("urls")[-1]
    assert msg["mode"] == "static"
    assert msg["status"] == "static mode (read from the source): no project Python (.venv)"
    rows = {r["name"]: r for r in msg["rows"]}
    assert rows["blog:archive"]["route"] == "/blog/archive/<int:year>/"
    assert rows["blog:archive"]["where"] == "blog/views.py:27"
    assert rows["shop:order"]["kind"] == "class" and rows["shop:order"]["i18n"]
    pane.send({"kind": "open", "index": rows["shop:order"]["index"]})
    assert window.opened == [(project / "shop" / "views.py", 18)]


def test_toggle_commands(project: Path) -> None:
    ctx, _window, _dj = start(project)
    ctx.run_cmd("django.toggle_urls_pane")
    ctx.run_cmd("django.toggle_diagram_pane")
    assert ctx.executed == [
        ("plugins.toggle_pane", {"pane": "django_map.urls"}),
        ("plugins.toggle_pane", {"pane": "django_map.diagram"}),
    ]


def test_model_diagram_of_an_app(project: Path) -> None:
    ctx, window, _dj = start(project)
    ctx.run_cmd("django.show_model_diagram")
    ctx.run_all()
    items, _ = window.panels[-1]
    assert [i.text for i in items][:3] == ["All apps", "blog", "shop"]
    window.pick("shop")
    pane = ctx.panes["diagram"]
    msg = pane.of("diagram")[-1]
    assert msg["title"] == "Models of shop"
    assert msg["text"].startswith("erDiagram\n")
    assert 'e_shop_Customer ||--o{ e_shop_Order : "customer"' in msg["text"]
    assert "e_shop_OrderItem" in msg["nodes"]
    assert pane.focused == 1
    pane.send({"kind": "open", "id": "e_shop_Order"})
    assert window.opened[-1] == (project / "shop" / "models.py", 15)
    pane.send({"kind": "rendered", "ok": False, "error": "Parse error"})
    assert "diagram: Parse error" in ctx.log.text("warning")
    pane.send({"kind": "ready"})  # a page loaded again gets the diagram again
    assert pane.of("diagram")[-1] == msg


def test_migration_graph_command_with_an_app(project: Path) -> None:
    ctx, _window, _dj = start(project)
    ctx.run_cmd("django.show_migration_graph", app="blog")
    ctx.run_all()
    msg = ctx.panes["diagram"].of("diagram")[-1]
    assert msg["title"] == "Migrations of blog"
    assert "m_blog__0001_initial --> m_blog__0002_post_tags" in msg["text"]
    assert "(squashes 2)" in msg["text"]


def test_applied_migrations_need_live_mode(project: Path) -> None:
    ctx, window, _dj = start(project)
    ctx.run_cmd("django.check_applied_migrations")
    ctx.run_all()
    assert window.errors[-1].startswith(
        "Django: Check Applied Migrations: the applied migrations need the project's Django"
    )


def test_applied_migrations_in_live_mode(project: Path) -> None:
    live = ScriptedBackend()
    live.answers["init"] = {"mode": "live", "root": str(project), "apps": []}
    live.answers["migrations"] = {
        "apps": [
            {
                "label": "blog",
                "local": True,
                "migrations": [
                    {"app": "blog", "name": "0001_initial", "parents": [], "replaces": []},
                    {
                        "app": "blog",
                        "name": "0002_more",
                        "parents": [["blog", "0001_initial"]],
                        "replaces": [],
                    },
                ],
            }
        ]
    }
    live.answers["applied_migrations"] = {
        "database": "default",
        "table_exists": True,
        "applied": [["blog", "0001_initial"]],
    }
    ctx, window, _dj = start(project, {"database": "replica"}, live=live)
    ctx.run_cmd("django.check_applied_migrations")
    ctx.run_all()
    assert ("applied_migrations", {"database": "replica"}) in live.requests
    assert window.statuses[-1] == "Django: database default: 1 migrations not applied (blog: 1)"
    window.pick("blog")
    text = ctx.panes["diagram"].of("diagram")[-1]["text"]
    assert "class m_blog__0001_initial applied" in text
    assert "class m_blog__0002_more pending" in text


def test_saving_a_py_file_reads_the_project_again(project: Path) -> None:
    live = ScriptedBackend()
    live.answers["init"] = {"mode": "live", "root": str(project), "apps": []}
    live.answers["urls"] = {"urls": []}
    ctx, _window, dj = start(project, {"refresh_delay_ms": 0}, live=live)
    view = FakeView('reverse("x")', path=project / "a.py")
    ctx.resolve(ctx.definitions[0](view, 10))
    p = dj.project()
    assert p is not None and p.mode == "live" and p.urls == []
    ctx.events.emit(api.Event("file_saved", view=view, path=project / "blog" / "urls.py"))
    ctx.events.emit(api.Event("file_saved", view=view, path=project / "blog" / "views.py"))
    ctx.run_all()
    assert live.stopped == 1  # once: the saves were debounced
    assert p.mode == "unknown" and p.urls is None
    # a template saved: only the template lookups are forgotten
    p.templates["x.html"] = {"path": None}
    ctx.events.emit(api.Event("file_saved", view=view, path=project / "templates" / "x.html"))
    assert p.templates == {}
    # off by the setting
    ctx.settings.own["refresh_on_save"] = False
    ctx.events.emit(api.Event("file_saved", view=view, path=project / "blog" / "urls.py"))
    ctx.run_all()
    assert live.stopped == 1


def test_views_using_this_template(project: Path) -> None:
    ctx, window, _dj = start(project)
    html = window.add(view_of(project, "blog/templates/blog/post_detail.html", syntax="html"))
    ctx.run_cmd("django.views_using_template", html)
    ctx.run_all()
    items, _ = window.panels[-1]
    assert [(i.text, i.hint) for i in items] == [
        ("blog.views.PostDetailView", "template_name · blog/views.py:22"),
        ("blog.views.api_post", "TemplateResponse · blog/views.py:36"),
    ]
    window.pick("blog.views.api_post")
    assert window.opened[-1] == (project / "blog" / "views.py", 35)


def test_template_of_this_view(project: Path) -> None:
    ctx, window, _dj = start(project)
    view = window.add(view_of(project, "shop/views.py"))
    text = view.text()
    view.set_selections(
        [(at(text, "get_object_or_404(Product"), at(text, "get_object_or_404(Product"))]
    )
    ctx.run_cmd("django.template_of_view", view)
    ctx.run_all()
    assert window.opened[-1] == (project / "shop" / "templates" / "shop" / "product_detail.html", 0)
    # a class-based view without template_name: static mode cannot tell
    view.set_selections([(at(text, "model = Order"), at(text, "model = Order"))])
    ctx.run_cmd("django.template_of_view", view)
    ctx.run_all()
    assert window.statuses[-1] == "Django: OrderView: no template found (static mode)"


def test_go_to_url_command(project: Path) -> None:
    ctx, window, _dj = start(project)
    ctx.run_cmd("django.go_to_url")
    ctx.run_all()
    items, _ = window.panels[-1]
    assert "shop:product-detail" in [i.text for i in items]
    window.pick("shop:product-detail")
    assert window.opened[-1] == (project / "shop" / "views.py", 13)


def test_refresh_command(project: Path) -> None:
    ctx, window, dj = start(project)
    view = view_of(project, "blog/views.py")
    ctx.resolve(ctx.definitions[0](view, at(view.text(), '"blog:post-list"')))
    p = dj.project()
    assert p is not None and p.mode == "static"
    ctx.run_cmd("django.refresh")
    assert p.mode == "unknown" and p.urls is None
    assert window.statuses[-1] == "Django: reading the project again…"
    ctx.run_all()
    assert p.mode == "static"


@pytest.mark.parametrize("value", [None, "x", -5])
def test_bad_settings_fall_back_to_defaults(project: Path, value: Any) -> None:
    _ctx, _window, dj = start(project, {"setup_timeout": value, "path_mappings": value})
    cfg = dj.config()
    assert cfg.path_mappings == {}
    assert cfg.setup_timeout == (2.0 if value == -5 else 30.0)


def live_project(project: Path) -> ScriptedBackend:
    live = ScriptedBackend()
    live.answers["init"] = {"mode": "live", "root": str(project), "apps": []}
    live.answers["urls"] = {"urls": []}
    return live


def test_a_settings_change_reads_the_project_again(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugin, "CONFIG_DELAY", 0)
    live = live_project(project)
    ctx, window, dj = start(project, live=live)
    view = FakeView('reverse("x")', path=project / "a.py")
    ctx.resolve(ctx.definitions[0](view, 10))
    p = dj.project()
    assert p is not None and p.mode == "live" and live.methods() == ["init", "urls"]
    # another plugin's setting: nothing happens
    ctx.events.emit(api.Event("settings_changed", keys=frozenset({"vim.enabled"})))
    ctx.run_all()
    assert live.stopped == 0 and p.urls == []
    # two of ours in a burst: one restart, the project read again at once (quietly)
    statuses = list(window.statuses)
    ctx.events.emit(api.Event("settings_changed", keys=frozenset({"django_map.settings_module"})))
    ctx.events.emit(api.Event("settings_changed", keys=frozenset({"django_map"})))
    ctx.run_all()
    assert live.stopped == 1
    assert p.mode == "live" and p.urls is None and live.methods().count("init") == 2
    assert window.statuses == statuses


def test_saving_project_json_reads_the_project_again(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugin, "CONFIG_DELAY", 0)
    live = live_project(project)
    ctx, _window, dj = start(project, {"refresh_on_save": False}, live=live)
    view = FakeView('reverse("x")', path=project / "a.py")
    ctx.resolve(ctx.definitions[0](view, 10))
    p = dj.project()
    assert p is not None and p.mode == "live"
    config = project / ".untitled" / "project.json"
    ctx.events.emit(api.Event("file_saved", view=view, path=config))
    ctx.run_all()
    assert live.stopped == 1 and live.methods().count("init") == 2
    # another JSON file of the project: only the template lookups are forgotten
    ctx.events.emit(api.Event("file_saved", view=view, path=project / "data.json"))
    ctx.run_all()
    assert live.stopped == 1


def test_static_only_switches_backends(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugin, "CONFIG_DELAY", 0)
    live = live_project(project)
    ctx, window, dj = start(project, live=live)
    window.add(view_of(project, "blog/views.py"))
    dj.warm_up()
    ctx.run_all()
    p = dj.project()
    assert p is not None and p.mode == "live"
    ctx.settings.own["static_only"] = True
    ctx.events.emit(api.Event("settings_changed", keys=frozenset({"django_map.static_only"})))
    ctx.run_all()
    assert live.stopped == 1 and p.live is None
    assert p.mode == "static" and p.reason == "django_map.static_only is on"
    assert window.statuses[-1] == "Django: static mode — django_map.static_only is on"
    ctx.settings.own["static_only"] = False
    ctx.events.emit(api.Event("settings_changed", keys=frozenset({"django_map.static_only"})))
    ctx.run_all()
    assert p.mode == "live" and p.live is live
    assert ctx.backend_calls.count(("main", "project")) == 1  # one handle, watched once


def test_a_failed_live_start_is_restarted_on_refresh(project: Path) -> None:
    live = ScriptedBackend()
    live.answers["init"] = api.BackendError(plugin.SETUP_FAILED, "django.setup() failed: boom")
    ctx, _window, dj = start(project, live=live)
    view = FakeView('reverse("x")', path=project / "a.py")
    ctx.resolve(ctx.definitions[0](view, 10))
    p = dj.project()
    assert p is not None and p.mode == "static" and p.reason.endswith("boom")
    live.set_state("ready")  # the process still runs: Django is half set up there
    ctx.run_cmd("django.refresh")
    ctx.run_all()
    assert live.stopped == 1  # a fresh process for the next init


def test_f12_in_static_mode_says_why_it_found_nothing(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugin, "EXPLAIN_DELAY", 0)
    ctx, window, _dj = start(project)
    view = FakeView(
        'reverse("nope")\nrender(r, "missing.html")\nreverse("blog:post-list")\nreverse("go")\n',
        path=project / "a.py",
    )
    text = view.text()
    assert ctx.resolve(ctx.definitions[0](view, at(text, '"nope"', 2))) == []
    ctx.run_all()
    reason = "static mode: no project Python (.venv)"
    assert window.statuses[-1] == f"Django: no URL pattern named 'nope' — {reason}"
    assert ctx.resolve(ctx.definitions[0](view, at(text, '"missing.html"', 2))) == []
    ctx.run_all()
    assert window.statuses[-1] == f"Django: template 'missing.html' not found — {reason}"
    # RedirectView: a view of Django itself, not in the project's source
    assert ctx.resolve(ctx.definitions[0](view, at(text, '"go"', 2))) == []
    ctx.run_all()
    assert (
        window.statuses[-1] == f"Django: the view of 'go' is not in the project's source — {reason}"
    )
    # found: nothing to explain
    before = len(window.statuses)
    assert ctx.resolve(ctx.definitions[0](view, at(text, '"blog:post-list"', 2)))
    ctx.run_all()
    assert len(window.statuses) == before


def test_f12_in_live_mode_explains_nothing(project: Path) -> None:
    live = live_project(project)
    ctx, window, _dj = start(project, live=live)
    view = FakeView('reverse("nope")', path=project / "a.py")
    assert ctx.resolve(ctx.definitions[0](view, 10)) == []
    ctx.run_all()
    statuses = list(window.statuses)
    assert ctx.resolve(ctx.definitions[0](view, 10)) == []
    assert ctx.pending == [] and window.statuses == statuses  # mode known: no check at all


# -- live mode runs the project's code: trusted folders only ---------------------------------
def untrusted_live(trusted: bool | None) -> ScriptedBackend:
    live = ScriptedBackend()
    live.answers["init"] = {"root": "/srv/p", "django": "6.0"}
    return live


@pytest.mark.parametrize("trusted", [False, None])
def test_untrusted_folder_or_old_editor_never_starts_live_mode(
    project: Path, trusted: bool | None
) -> None:
    live = untrusted_live(trusted)
    window = DjWindow(project)
    ctx = DjContext(window, None, live=live, trusted=trusted)
    plugin.activate(ctx)
    assert plugin.PLUGIN is not None
    dj = plugin.PLUGIN
    window.add(view_of(project, "blog/views.py"))
    dj.warm_up()
    ctx.run_all()
    p = dj.project()
    assert p is not None and p.mode == "static" and p.live is None
    assert "needs a trusted folder" in p.reason
    assert ctx.backend_calls.count(("main", "project")) == 0  # the live handle was never made
    assert not [r for r in live.requests if r[0] == "init"]


def test_trusting_the_folder_starts_live_mode(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = untrusted_live(False)
    window = DjWindow(project)
    ctx = DjContext(window, None, live=live, trusted=False)
    plugin.activate(ctx)
    assert plugin.PLUGIN is not None
    dj = plugin.PLUGIN
    window.add(view_of(project, "blog/views.py"))
    dj.warm_up()
    ctx.run_all()
    p = dj.project()
    assert p is not None and p.mode == "static"
    ctx.trusted = True
    ctx.events.emit(api.Event("trust_changed"))
    ctx.run_all()
    dj.warm_up()
    ctx.run_all()
    assert p.mode == "live" and p.live is live
    assert [r for r in live.requests if r[0] == "init"]


def test_live_mode_asks_about_the_project_folder(project: Path) -> None:
    live = untrusted_live(True)
    ctx, window, dj = start(project, live=live)
    window.add(view_of(project, "blog/views.py"))
    dj.warm_up()
    ctx.run_all()
    assert project in ctx.trust_asked
    p = dj.project()
    assert p is not None and p.mode == "live"
