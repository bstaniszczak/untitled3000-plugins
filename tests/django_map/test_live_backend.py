"""The live backend with real Django: run by the editor's own backend runner in a separate
process (``runner.py``) against the test project — URLs, templates, models, migrations, the
applied state (SQLite, a temporary file), the database guard, and what happens when the
settings fail or Django is set up twice."""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from django_map.django_map_backend import common, live
from django_map.django_map_backend.static import StaticProject

from .runner import FIXTURE, Runner, RunnerError

MODULE = "django_map_backend.live"


def copy_project(dest: Path) -> Path:
    shutil.copytree(FIXTURE, dest, ignore=shutil.ignore_patterns("__pycache__", "*.sqlite3"))
    return dest


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return copy_project(tmp_path_factory.mktemp("live") / "mysite")


@pytest.fixture(scope="module")
def backend(project: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Runner]:
    db = tmp_path_factory.mktemp("db") / "applied.sqlite3"
    r = Runner(MODULE, project, env={"DJANGO_MAP_TEST_DB": str(db)})
    r.db = db  # type: ignore[attr-defined]
    try:
        r.request("init", {})
        yield r
    finally:
        r.close()


def by_name(urls: list[dict]) -> dict[str, dict]:
    return {u["full_name"]: u for u in urls if u["full_name"]}


def test_init_reports_the_project(backend: Runner, project: Path) -> None:
    info = backend.request("init", {})  # again with the same params: the same answer
    assert info["mode"] == "live"
    assert os.path.normcase(info["root"]) == os.path.normcase(str(project))
    assert info["settings_module"] == "mysite.settings"
    assert info["settings_source"] == "manage.py"
    assert info["django"].startswith("6.")
    labels = [a["label"] for a in info["apps"]]
    assert labels[-2:] == ["blog", "shop"] and "admin" in labels
    dirs = [(Path(d["dir"]), d["app"]) for d in info["template_dirs"]]
    assert dirs[0] == (project / "templates", None)
    assert (project / "blog" / "templates", "blog") in dirs
    assert any(app == "admin" for _, app in dirs)  # django.contrib.admin's templates


def test_init_with_other_settings_needs_a_restart(backend: Runner) -> None:
    with pytest.raises(RunnerError) as e:
        backend.request("init", {"settings_module": "other.settings"})
    assert e.value.code == live.RESTART_NEEDED


def test_urls_flattened(backend: Runner, project: Path) -> None:
    urls = backend.request("urls")["urls"]
    named = by_name(urls)
    detail = named["blog:post-detail"]
    assert detail["route"] == "/blog/<int:pk>/"
    assert detail["pattern"] == "<int:pk>/"
    assert detail["view"] == "blog.views.PostDetailView" and detail["kind"] == "class"
    assert Path(detail["file"]) == project / "blog" / "views.py" and detail["line"] == 20
    assert detail["app"] == "blog"
    # a second instance of the same URL module
    assert named["old-blog:post-detail"]["app_names"] == ["blog"]
    assert named["old-blog:post-detail"]["namespaces"] == ["old-blog"]
    # nested include with a (patterns, app_name) tuple, re_path
    api_post = named["blog:api:post"]
    assert api_post["route"] == "/blog/api/posts/(?P<pk>[0-9]+)/"
    assert api_post["regex"] and api_post["namespaces"] == ["blog", "api"]
    # decorators unwrapped: the view's own file and line, decorators as written
    archive = named["blog:archive"]
    assert archive["view"] == "blog.views.archive" and archive["line"] == 27
    assert archive["decorators"] == ["login_required", "require_GET"]
    assert named["shop:product-detail"]["decorators"] == ["never_cache"]
    # i18n_patterns: the default language's prefix
    order = named["shop:order"]
    assert order["route"] == "/en/shop/orders/<int:pk>/" and order["i18n"]
    assert order["view"] == "shop.views.OrderView"
    # a view of Django itself
    assert named["go"]["view"] == "django.views.generic.base.RedirectView"
    assert named["go"]["file"].endswith("base.py")
    # the admin site, flattened
    assert named["admin:index"]["route"] == "/admin/"
    assert named["home"]["urlconf"] == "mysite.urls"


def test_reverse_target(backend: Runner) -> None:
    out = backend.request("reverse_target", {"name": "blog:post-list"})
    assert [m["full_name"] for m in out["matches"]] == ["blog:post-list"]  # the default instance
    out = backend.request("reverse_target", {"name": "old-blog:post-list"})
    assert [m["full_name"] for m in out["matches"]] == ["old-blog:post-list"]
    assert backend.request("reverse_target", {"name": "nope"})["matches"] == []


def test_the_static_reading_agrees_with_django(backend: Runner, project: Path) -> None:
    every = backend.request("urls")["urls"]
    live_urls = {
        u["full_name"]: (u["route"], u["view"], u["kind"], u["line"])
        for u in every
        if u["full_name"] and "admin" not in u["namespaces"] and u["full_name"] != "go"
    }
    manage = common.find_manage_dir(str(project))
    assert manage is not None
    sp = StaticProject(str(project), manage, "mysite.settings", "manage.py")
    static = sp.urls()
    static_urls = {
        u["full_name"]: (u["route"], u["view"], u["kind"], u["line"])
        for u in static
        if u["full_name"] and u["kind"] != "admin" and u["full_name"] != "go"
    }
    assert static_urls == live_urls
    # the admin site's own URLs: the names and routes Django generates (its registrations
    # of third-party models, e.g. auth's, are not read statically)
    live_admin = {u["full_name"]: u["route"] for u in every if "admin" in u["namespaces"]}
    static_admin = {u["full_name"]: u["route"] for u in static if u["kind"] == "admin"}
    assert static_admin and static_admin.items() <= live_admin.items()


def test_templates(backend: Runner, project: Path) -> None:
    t = backend.request("template", {"name": "blog/post_list.html"})
    assert Path(t["path"]) == project / "blog" / "templates" / "blog" / "post_list.html"
    assert t["app"] == "blog"
    assert Path(t["tried"][0]) == project / "templates" / "blog" / "post_list.html"
    assert Path(backend.request("template", {"name": "base.html"})["path"]) == (
        project / "templates" / "base.html"
    )
    admin = backend.request("template", {"name": "admin/base.html"})
    assert admin["app"] == "admin" and admin["path"].endswith("base.html")
    missing = backend.request("template", {"name": "nope.html"})
    assert missing["path"] is None and len(missing["tried"]) >= 3


def test_models(backend: Runner, project: Path) -> None:
    apps = {a["label"]: a for a in backend.request("models", {})["apps"]}
    shop = {m["name"]: m for m in apps["shop"]["models"]}
    fields = {f["name"]: f for f in shop["Order"]["fields"]}
    assert fields["customer"]["relation"] == {
        "kind": "fk",
        "to": "shop.Customer",
        "through": None,
        "auto_through": False,
        "related_name": "orders",
    }
    assert fields["products"]["relation"]["kind"] == "m2m"
    assert fields["products"]["relation"]["through"] == "shop.OrderItem"
    assert fields["products"]["relation"]["auto_through"] is False
    assert fields["note"]["null"]
    tags = {f["name"]: f for f in shop["Product"]["fields"]}["tags"]["relation"]
    assert tags["to"] == "blog.Tag" and tags["auto_through"] is True
    customer = {f["name"]: f for f in shop["Customer"]["fields"]}
    assert customer["user"]["relation"]["kind"] == "o2o"
    assert customer["user"]["relation"]["to"] == "auth.User"
    assert {f["name"]: f for f in shop["Product"]["fields"]}["slug"]["pk"]
    item = {f["name"]: f for f in shop["OrderItem"]["fields"]}
    assert item["parent"]["relation"]["to"] == "shop.OrderItem"
    assert shop["OrderItem"]["table"] == "shop_order_items"
    assert Path(shop["Order"]["file"]) == project / "shop" / "models.py"
    assert shop["Order"]["line"] == 16
    blog = {m["name"]: m for m in apps["blog"]["models"]}
    assert "TimeStamped" not in blog  # abstract
    assert [f["name"] for f in blog["Post"]["fields"]][:2] == ["id", "created"]  # inherited
    assert blog["FeaturedPost"]["proxy"] and blog["FeaturedPost"]["proxy_for"] == "blog.Post"
    only = backend.request("models", {"app": "blog"})["apps"]
    assert [a["label"] for a in only] == ["blog"]


def test_migrations(backend: Runner, project: Path) -> None:
    out = backend.request("migrations", {})
    assert out["applied_known"] is False
    apps = {a["label"]: a for a in out["apps"]}
    assert apps["blog"]["local"] and not apps["auth"]["local"]
    blog = {m["name"]: m for m in apps["blog"]["migrations"]}
    assert set(blog) == {
        "0001_initial",
        "0001_squashed_0002_post_tags",
        "0002_post_tags",
        "0003_post_summary",
    }
    squash = blog["0001_squashed_0002_post_tags"]
    assert squash["replaces"] == [["blog", "0001_initial"], ["blog", "0002_post_tags"]]
    assert squash["initial"] and squash["applied"] is None
    assert blog["0003_post_summary"]["parents"] == [["blog", "0002_post_tags"]]
    assert Path(blog["0003_post_summary"]["file"]).name == "0003_post_summary.py"
    shop = {m["name"]: m for m in apps["shop"]["migrations"]}
    parents = shop["0001_initial"]["parents"]
    assert ["blog", "0001_initial"] in parents
    assert any(app == "auth" for app, _ in parents)  # swappable AUTH_USER_MODEL


def test_applied_migrations_read_only(backend: Runner) -> None:
    db: Path = backend.db  # type: ignore[attr-defined]
    out = backend.request("applied_migrations", {})
    assert out == {"database": "default", "table_exists": False, "applied": [], "missing": str(db)}
    assert not db.exists()  # a missing SQLite file is not created
    c = sqlite3.connect(db)
    c.execute("create table other (x integer)")
    c.commit()
    c.close()
    assert backend.request("applied_migrations", {})["table_exists"] is False
    c = sqlite3.connect(db)
    c.execute(
        "create table django_migrations (id integer primary key, app varchar(255),"
        " name varchar(255), applied datetime)"
    )
    c.executemany(
        "insert into django_migrations (app, name, applied) values (?, ?, '2026-01-01')",
        [("blog", "0001_initial"), ("blog", "0002_post_tags")],
    )
    c.commit()
    c.close()
    before = db.read_bytes()
    out = backend.request("applied_migrations", {})
    assert out["table_exists"] and out["applied"] == [
        ["blog", "0001_initial"],
        ["blog", "0002_post_tags"],
    ]
    assert db.read_bytes() == before  # nothing written
    with pytest.raises(RunnerError) as e:
        backend.request("applied_migrations", {"database": "nope"})
    assert e.value.code == live.BAD_REQUEST


def test_views_using_template(backend: Runner, project: Path) -> None:
    views = backend.request("views_using_template", {"name": "blog/post_detail.html"})["views"]
    assert [(v["view"], v["via"], v["line"]) for v in views] == [
        ("blog.views.PostDetailView", "template_name", 22),
        ("blog.views.api_post", "TemplateResponse", 36),
    ]
    # a ListView's default name
    views = backend.request("views_using_template", {"name": "blog/post_list.html"})["views"]
    assert [(v["view"], v["via"]) for v in views] == [("blog.views.PostListView", "default name")]
    # as_view(template_name=…) in a URL conf
    views = backend.request("views_using_template", {"name": "shop/order.html"})["views"]
    assert [(v["view"], v["via"]) for v in views] == [("shop.urls", "template_name=")]


def test_view_templates(backend: Runner) -> None:
    out = backend.request("view_templates", {"rel": "shop/views.py", "qualname": "OrderView"})
    assert out == {"names": ["shop/order_detail.html"], "via": "default name"}
    out = backend.request("view_templates", {"rel": "shop/views.py", "qualname": "ProductListView"})
    assert out["names"] == ["shop/product_list.html"]
    out = backend.request("view_templates", {"rel": "shop/views.py", "qualname": "product_detail"})
    assert out == {"names": []}
    assert (
        backend.request("view_templates", {"rel": "shop/views.py", "qualname": "Nope"})["names"]
        == []
    )


def test_methods_before_init(tmp_path: Path) -> None:
    r = Runner(MODULE, copy_project(tmp_path / "p"))
    try:
        with pytest.raises(RunnerError) as e:
            r.request("urls")
        assert e.value.code == live.NOT_READY
    finally:
        r.close()


def test_settings_that_fail_to_import(tmp_path: Path) -> None:
    root = copy_project(tmp_path / "p")
    settings = root / "mysite" / "settings.py"
    settings.write_text(settings.read_text(encoding="utf-8") + "\nimport not_installed_pkg\n")
    r = Runner(MODULE, root)
    try:
        with pytest.raises(RunnerError) as e:
            r.request("init", {})
        assert e.value.code == live.SETUP_FAILED
        assert "No module named 'not_installed_pkg'" in e.value.message
        assert "Traceback" not in e.value.message and "not_installed_pkg" in str(e.value.data)
    finally:
        r.close()


def test_no_manage_py(tmp_path: Path) -> None:
    (tmp_path / "x").mkdir()
    r = Runner(MODULE, tmp_path / "x")
    try:
        with pytest.raises(RunnerError) as e:
            r.request("init", {})
        assert e.value.code == live.NO_SETTINGS
    finally:
        r.close()


def test_a_project_that_queries_while_imported_is_stopped(tmp_path: Path) -> None:
    root = copy_project(tmp_path / "p")
    apps = root / "blog" / "apps.py"
    apps.write_text(
        apps.read_text(encoding="utf-8")
        + "\n    def ready(self) -> None:\n"
        + "        from django.db import connection\n\n"
        + "        connection.cursor()\n",
        encoding="utf-8",
    )
    env = {"DJANGO_MAP_TEST_DB": str(tmp_path / "db.sqlite3")}
    r = Runner(MODULE, root, env=env)
    try:
        with pytest.raises(RunnerError) as e:
            r.request("init", {})
        assert e.value.code == live.DATABASE_BLOCKED
        assert "django_map.allow_database" in e.value.message
        assert not (tmp_path / "db.sqlite3").exists()
    finally:
        r.close()
    r = Runner(MODULE, root, env=env)
    try:
        assert r.request("init", {"allow_database": True})["mode"] == "live"
    finally:
        r.close()


def test_project_modules_named_like_plugin_files(tmp_path: Path) -> None:
    """The runner puts the plugin folder first on sys.path; ``init`` takes it away, so the
    project's own ``main`` / ``refs`` modules import."""
    root = copy_project(tmp_path / "p")
    (root / "main.py").write_text('WHO = "project"\n', encoding="utf-8")
    settings = root / "mysite" / "settings.py"
    settings.write_text(
        settings.read_text(encoding="utf-8") + '\nimport main\n\nassert main.WHO == "project"\n',
        encoding="utf-8",
    )
    r = Runner(MODULE, root)
    try:
        assert r.request("init", {})["mode"] == "live"
    finally:
        r.close()


def test_settings_module_and_manage_dir_from_params(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    copy_project(root / "src")
    (root / "src" / "manage.py").unlink()
    r = Runner(MODULE, root, env={"DJANGO_SETTINGS_MODULE": "ignored.settings"})
    try:
        info = r.request("init", {"manage_dir": "src", "settings_module": "mysite.settings"})
        assert info["settings_source"] == "setting"
        assert Path(info["manage_dir"]) == root / "src"
        named = by_name(r.request("urls")["urls"])
        assert Path(named["home"]["file"]) == root / "src" / "blog" / "views.py"
    finally:
        r.close()
