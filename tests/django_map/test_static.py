"""Static mode: the test project read with ``ast`` only — settings, URLs, templates,
models, migrations — and the handlers' errors."""

from __future__ import annotations

from pathlib import Path

import pytest

from django_map.django_map_backend import static
from django_map.django_map_backend.static import SettingsReader, StaticProject

from .fakes_dj import FakeServer, RpcError


def read(project: Path) -> StaticProject:
    return StaticProject(str(project), str(project), "mysite.settings", "manage.py")


def test_settings(project: Path) -> None:
    sp = read(project)
    assert sp.settings["ROOT_URLCONF"] == "mysite.urls"
    assert sp.settings["BASE_DIR"] == str(project)
    assert sp.language == "en"
    assert [d["dir"] for d in sp.template_dirs()] == [
        str(project / "templates"),
        str(project / "blog" / "templates"),
        str(project / "shop" / "templates"),
    ]
    apps = {a["label"]: a for a in sp.apps()}
    assert apps["blog"]["name"] == "blog" and apps["blog"]["path"] == str(project / "blog")
    assert apps["admin"]["path"] is None  # not part of the project


def test_settings_package_with_star_imports(tmp_path: Path) -> None:
    pkg = tmp_path / "conf" / "settings"
    pkg.mkdir(parents=True)
    (tmp_path / "conf" / "__init__.py").write_text("")
    (pkg / "__init__.py").write_text("from .dev import *\n")
    (pkg / "base.py").write_text(
        "import os\n"
        "BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))\n"
        "INSTALLED_APPS = ['a']\n"
        "TEMPLATES = [{'DIRS': [os.path.join(BASE_DIR, 'tpl')], 'APP_DIRS': False}]\n"
        "SECRET = os.environ.get('SECRET', 'dev')\n"
        "UNKNOWN = compute()\n"
    )
    (pkg / "dev.py").write_text(
        "from conf.settings.base import *\nINSTALLED_APPS += ['b']\nROOT_URLCONF = 'conf.urls'\n"
    )
    sp = StaticProject(str(tmp_path), str(tmp_path), "conf.settings", "setting")
    assert sp.settings["INSTALLED_APPS"] == ["a", "b"]
    assert sp.settings["BASE_DIR"] == str(tmp_path)
    assert sp.settings["SECRET"] == "dev"
    assert "UNKNOWN" not in sp.settings
    assert sp.template_dirs() == [{"dir": str(tmp_path / "tpl"), "app": None}]


def test_settings_reader_survives_cycles(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("from b import *\nX = 1\n")
    (tmp_path / "b.py").write_text("from a import *\nY = 2\n")

    def module_file(m: str) -> str | None:
        p = tmp_path / f"{m}.py"
        return str(p) if p.exists() else None

    assert SettingsReader(module_file).read("a") == {"X": 1, "Y": 2}


def test_urls(project: Path) -> None:
    urls = read(project).urls()
    admin = urls[0]
    assert (admin["route"], admin["kind"], admin["view"]) == (
        "/admin/",
        "include",
        "django.contrib.admin.site.urls",
    )
    named = {u["full_name"]: u for u in urls if u["full_name"]}
    assert named["old-blog:api:post"]["app_names"] == ["blog", "api"]
    assert (
        named["go"]["view"] == "django.views.generic.RedirectView" and named["go"]["file"] is None
    )
    order = named["shop:order"]
    assert order["urlconf"] == "shop.urls" and order["urlconf_line"] == 10
    assert Path(order["file"]) == project / "shop" / "views.py"


def test_url_conf_shapes(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("from .views import index  # re-exported\n")
    (tmp_path / "app" / "views.py").write_text("def index(r): ...\nclass V: ...\n")
    (tmp_path / "app" / "more.py").write_text(
        "from django.urls import path\nfrom app import views\n"
        "app_name = 'more'\nurlpatterns = [path('m/', views.V.as_view(), name='m')]\n"
    )
    (tmp_path / "urls.py").write_text(
        "import app.more\n"
        "from django.urls import include, path, re_path\n"
        "import app\n"
        "local = [path('l/', app.index, name='l')]\n"
        "urlpatterns = [\n"
        "    path('a/', include(app.more)),\n"
        "    path('b/', include(local, namespace='loc')),\n"
        "    path('c/', include([path('x/', app.index, name='inline')])),\n"
        "    re_path(r'^d/(?P<n>\\d+)$', app.index, name='regex'),\n"
        "    path('e/', include('missing.module')),\n"
        "    *[path('s/', app.index, name='star')],\n"
        "]\n"
        "urlpatterns += [path('f/', include(local))]\n"
    )
    (tmp_path / "settings.py").write_text("ROOT_URLCONF = 'urls'\nINSTALLED_APPS = ['app']\n")
    sp = StaticProject(str(tmp_path), str(tmp_path), "settings", "setting")
    got = [(u["route"], u["full_name"], u["view"], u["line"]) for u in sp.urls()]
    assert got == [
        ("/a/m/", "more:m", "app.views.V", 2),
        ("/b/l/", "loc:l", "app.index", 1),
        ("/c/x/", "inline", "app.index", 1),
        ("/d/(?P<n>\\d+)", "regex", "app.index", 1),
        ("/s/", "star", "app.index", 1),
        ("/f/l/", "l", "app.index", 1),
    ]
    files = {u["full_name"]: u["file"] for u in sp.urls()}
    assert files["loc:l"] == str(tmp_path / "app" / "views.py")  # through __init__'s import


def test_templates(project: Path) -> None:
    sp = read(project)
    t = sp.template("blog/post_list.html")
    assert t["path"] == str(project / "blog" / "templates" / "blog" / "post_list.html")
    assert t["app"] == "blog" and len(t["tried"]) == 2
    missing = sp.template("admin/base.html")
    assert missing["path"] is None and len(missing["tried"]) == 3


def test_models(project: Path) -> None:
    apps = {a["label"]: a for a in read(project).models()}
    shop = {m["name"]: m for m in apps["shop"]["models"]}
    order = {f["name"]: f for f in shop["Order"]["fields"]}
    assert order["id"]["implicit"] and order["id"]["type"] == "BigAutoField"
    assert order["customer"]["relation"]["to"] == "shop.Customer"
    assert order["customer"]["relation"]["related_name"] == "orders"
    assert order["products"]["relation"]["through"] == "shop.OrderItem"
    assert not order["products"]["relation"]["auto_through"]
    assert order["note"]["null"]
    customer = {f["name"]: f for f in shop["Customer"]["fields"]}
    assert customer["user"]["relation"] == {
        "kind": "o2o",
        "to": "auth.User",
        "through": None,
        "auto_through": True,
        "related_name": None,
    }
    assert customer["user"]["unique"]
    product = {f["name"]: f for f in shop["Product"]["fields"]}
    assert "id" not in product and product["slug"]["pk"]
    assert product["tags"]["relation"]["to"] == "blog.Tag"
    item = {f["name"]: f for f in shop["OrderItem"]["fields"]}
    assert item["parent"]["relation"]["to"] == "shop.OrderItem"  # "self"
    assert item["product"]["relation"]["to"] == "shop.Product"  # a string name
    assert shop["OrderItem"]["table"] == "shop_order_items"
    blog = {m["name"]: m for m in apps["blog"]["models"]}
    assert blog["TimeStamped"]["abstract"]
    assert [f["name"] for f in blog["Post"]["fields"]][:3] == ["id", "created", "title"]
    assert blog["FeaturedPost"]["proxy"]
    assert [a["label"] for a in read(project).models("blog")] == ["blog"]


def test_migrations(project: Path) -> None:
    apps = {a["label"]: a for a in read(project).migrations()}
    blog = {m["name"]: m for m in apps["blog"]["migrations"]}
    assert blog["0001_squashed_0002_post_tags"]["replaces"] == [
        ["blog", "0001_initial"],
        ["blog", "0002_post_tags"],
    ]
    assert blog["0001_initial"]["initial"] and blog["0001_initial"]["applied"] is None
    assert blog["0003_post_summary"]["parents"] == [["blog", "0002_post_tags"]]
    shop = apps["shop"]["migrations"][0]
    assert shop["parents"] == [["blog", "0001_initial"], ["auth", "__first__"]]
    assert shop["line"] == 8


def test_views_using_template(project: Path) -> None:
    views = read(project).views_using_template("shop/order.html")
    assert [(v["view"], v["via"], v["line"]) for v in views] == [
        ("shop.urls", "template_name=", 10)
    ]


def call(handlers: static.StaticHandlers, method: str, params: dict) -> object:
    return getattr(handlers, method)(params)


def test_handlers(project: Path, tmp_path: Path) -> None:
    server = FakeServer()
    h = static.setup(server)
    assert set(server.methods) == set(static.METHODS)
    with pytest.raises(RpcError) as e:
        call(h, "urls", {})
    assert e.value.code == static.NOT_READY
    with pytest.raises(RpcError) as e:
        call(h, "init", {"root": str(tmp_path / "empty")})
    assert e.value.code == static.NO_SETTINGS and "no manage.py" in e.value.message
    with pytest.raises(RpcError) as e:
        call(h, "init", {"root": str(project), "settings_module": "nope.settings"})
    assert "not found" in e.value.message
    info = call(h, "init", {"root": str(project)})
    assert isinstance(info, dict) and info["mode"] == "static"
    assert info["settings_source"] == "manage.py" and info["django"] is None
    out = call(h, "reverse_target", {"name": "shop:order"})
    assert isinstance(out, dict) and [m["route"] for m in out["matches"]] == [
        "/en/shop/orders/<int:pk>/"
    ]
    with pytest.raises(RpcError) as e:
        call(h, "applied_migrations", {})
    assert e.value.code == static.LIVE_ONLY
    assert call(h, "view_templates", {"rel": "x.py", "qualname": "X"}) == {"names": []}
