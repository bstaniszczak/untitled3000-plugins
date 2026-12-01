"""The editor side with the real live backend (the editor's runner + Django in a separate
process): definitions and hovers from Django's own resolver, the template of a class-based
view, the applied migrations, and a save that restarts the backend to read the project
again."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from untitled3000 import api

from django_map import main as plugin

from .fakes_dj import DjContext, DjWindow, FakeView, RunnerBackend


@pytest.fixture
def live(project: Path, tmp_path: Path) -> Iterator[RunnerBackend]:
    b = RunnerBackend(project, env={"DJANGO_MAP_TEST_DB": str(tmp_path / "db.sqlite3")})
    yield b
    b.close()


def start(project: Path, live: RunnerBackend, **settings: object) -> tuple[DjContext, DjWindow]:
    window = DjWindow(project)
    ctx = DjContext(window, dict(settings), live=live)
    plugin.activate(ctx)
    return ctx, window


def test_definition_and_hover_from_django(project: Path, live: RunnerBackend) -> None:
    ctx, _window = start(project, live)
    text = 'from django.urls import reverse\nreverse("blog:archive", args=[2026])\n'
    view = FakeView(text, path=project / "x.py")
    pos = text.index("blog:archive") + 2
    [loc] = ctx.resolve(ctx.definitions[0](view, pos))
    assert (loc.path, loc.line) == (project / "blog" / "views.py", 26)
    hover = ctx.resolve(ctx.hovers[0](view, pos))
    assert "decorators: `@login_required` `@require_GET`" in hover.markdown
    assert "static" not in hover.markdown
    p = plugin.PLUGIN.project() if plugin.PLUGIN else None
    assert p is not None and p.mode == "live" and p.info is not None
    assert p.info["django"].startswith("6.")
    assert ctx.static.methods() == []
    # a template of django.contrib.admin, outside the project: the same machine, so it opens
    html = FakeView('{% extends "admin/base.html" %}', path=project / "t.html", syntax="html")
    [loc] = ctx.resolve(ctx.definitions[0](html, 15))
    assert loc.path.name == "base.html" and "admin" in loc.path.parts


def test_template_of_a_class_based_view(project: Path, live: RunnerBackend) -> None:
    ctx, window = start(project, live)
    view = window.add(
        FakeView((project / "shop" / "views.py").read_text(), path=project / "shop" / "views.py")
    )
    text = view.text()
    pos = text.index("model = Order")
    view.set_selections([(pos, pos)])
    ctx.run_cmd("django.template_of_view", view)
    ctx.run_all()
    assert window.statuses[-1] == "Django: OrderView: template shop/order_detail.html not found"
    (project / "shop" / "templates" / "shop" / "order_detail.html").write_text("x")
    p = plugin.PLUGIN.project() if plugin.PLUGIN else None
    assert p is not None
    p.templates.clear()
    ctx.run_cmd("django.template_of_view", view)
    ctx.run_all()
    assert window.opened[-1] == (project / "shop" / "templates" / "shop" / "order_detail.html", 0)


def test_check_applied_migrations(project: Path, live: RunnerBackend, tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite3"
    c = sqlite3.connect(db)
    c.execute(
        "create table django_migrations (id integer primary key, app varchar(255),"
        " name varchar(255), applied datetime)"
    )
    c.execute(
        "insert into django_migrations (app, name, applied)"
        " values ('blog', '0001_squashed_0002_post_tags', '2026-01-01')"
    )
    c.commit()
    c.close()
    ctx, window = start(project, live)
    ctx.run_cmd("django.check_applied_migrations")
    ctx.run_all()
    status = window.statuses[-1]
    assert status.startswith("Django: database default: ")
    assert "blog: 1" in status  # 0003_post_summary (the squash covers 0001 and 0002)
    items, _ = window.panels[-1]
    assert items[0].text == "blog"  # the app with migrations not applied first
    window.pick("blog")
    text = ctx.panes["diagram"].of("diagram")[-1]["text"]
    applied = "m_blog__0001_initial,m_blog__0001_squashed_0002_post_tags,m_blog__0002_post_tags"
    assert f"class {applied} applied" in text
    assert "class m_blog__0003_post_summary pending" in text


def test_a_save_restarts_the_backend(project: Path, live: RunnerBackend) -> None:
    ctx, _window = start(project, live, refresh_delay_ms=0)
    view = FakeView('reverse("blog:feed")', path=project / "x.py")
    assert ctx.resolve(ctx.definitions[0](view, 10)) == []
    assert live.starts == 1
    urls = project / "blog" / "urls.py"
    urls.write_text(
        urls.read_text().replace(
            'path("archive/<int:year>/", views.archive, name="archive"),',
            'path("archive/<int:year>/", views.archive, name="archive"),\n'
            '    path("feed/", views.home, name="feed"),',
        )
    )
    ctx.events.emit(api.Event("file_saved", view=view, path=urls))
    ctx.run_all()
    [loc] = ctx.resolve(ctx.definitions[0](view, 10))
    assert (loc.path.name, loc.line) == ("views.py", 11)
    assert live.starts == 2  # Django cannot be set up twice: a new process
