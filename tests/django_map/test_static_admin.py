"""Static mode and the admin: the URL names a mounted admin site generates
(``admin:<app_label>_<model_name>_<action>``), read from the registrations in the source —
default and custom sites, every form of ``register``, app labels from ``apps.py`` /
``Meta.app_label`` / the module, and a lenient match when the label is only a guess."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django_map import present
from django_map.django_map_backend import common
from django_map.django_map_backend.static import StaticProject

from .fakes_dj import FakeView
from .test_plugin import start


def write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


SETTINGS = (
    "INSTALLED_APPS = [\n"
    "    'django.contrib.admin',\n"
    "    'django.contrib.auth',\n"
    "    'proj.shop',\n"
    "    'proj.blog.apps.BlogConfig',\n"
    "]\n"
    "ROOT_URLCONF = 'proj.urls'\n"
)

PROJECT = {
    "manage.py": "import os\nos.environ.setdefault('DJANGO_SETTINGS_MODULE', 'proj.settings')\n",
    "proj/__init__.py": "",
    "proj/settings.py": SETTINGS,
    "proj/urls.py": (
        "from django.contrib import admin\n"
        "from django.urls import include, path\n"
        "from proj.sites import ops_site, named_site\n"
        "from rest_framework.routers import DefaultRouter\n"
        "router = DefaultRouter()\n"
        "urlpatterns = [\n"
        "    path('admin/', admin.site.urls),\n"
        "    path('_ops/', ops_site.urls),\n"
        "    path('named/', include(named_site.urls)),\n"
        "    path('api/', include(router.urls)),\n"
        "]\n"
    ),
    "proj/sites.py": (
        "from django.contrib import admin\n"
        "from django.contrib.admin import AdminSite\n"
        "class OpsSite(admin.AdminSite):\n"
        "    def __init__(self, name='ops'):\n"
        "        super().__init__(name)\n"
        "ops_site = OpsSite()\n"
        "named_site = AdminSite(name='named')\n"
    ),
    # shop: a package entry whose apps.py sets the label; models in two modules
    "proj/shop/__init__.py": "",
    "proj/shop/apps.py": (
        "from django.apps import AppConfig\n"
        "class ShopConfig(AppConfig):\n"
        "    name = 'proj.shop'\n"
        "    label = 'store'\n"
    ),
    "proj/shop/models.py": (
        "from django.db import models\n"
        "class Order(models.Model): ...\n"
        "class Customer(models.Model): ...\n"
        "class Tag(models.Model):\n"
        "    class Meta:\n"
        "        app_label = 'tags'\n"
    ),
    "proj/shop/catalogue_models.py": (
        "from django.db import models\nclass CatalogueVersion(models.Model): ...\n"
    ),
    "proj/shop/admin.py": (
        "from django.contrib import admin\n"
        "from proj.sites import ops_site\n"
        "from . import admin_catalogue  # noqa: F401\n"
        "from .models import Customer, Order, Tag\n"
        "\n"
        "@admin.register(Order)\n"
        "class OrderAdmin(admin.ModelAdmin): ...\n"
        "\n"
        "class CustomerAdmin(admin.ModelAdmin): ...\n"
        "\n"
        "admin.site.register(Customer, CustomerAdmin)\n"
        "admin.site.register([Tag])\n"
        "ops_site.register(Order, OrderAdmin)\n"
    ),
    "proj/shop/admin_catalogue.py": (
        "from django.contrib.admin import ModelAdmin, register\n"
        "from proj.shop.catalogue_models import CatalogueVersion\n"
        "from proj.sites import named_site\n"
        "\n"
        "@register(CatalogueVersion)\n"
        "class CatalogueVersionAdmin(ModelAdmin): ...\n"
        "\n"
        "@register(CatalogueVersion, site=named_site)\n"
        "class NamedCatalogueAdmin(ModelAdmin): ...\n"
    ),
    # blog: an AppConfig entry with a label; a star import in admin.py
    "proj/blog/__init__.py": "",
    "proj/blog/apps.py": (
        "from django.apps import AppConfig\n"
        "class BlogConfig(AppConfig):\n"
        "    name = 'proj.blog'\n"
        "    label = 'news'\n"
    ),
    "proj/blog/models.py": "from django.db import models\nclass Post(models.Model): ...\n",
    "proj/blog/admin.py": (
        "from django.contrib.admin import site\nfrom .models import *\nsite.register(Post)\n"
    ),
    # not an app in INSTALLED_APPS: the label is only a guess
    "proj/extra/__init__.py": "",
    "proj/extra/models.py": "from django.db import models\nclass Note(models.Model): ...\n",
    "proj/extra/admin.py": (
        "from django.contrib import admin\nfrom proj.extra.models import Note\n"
        "admin.site.register(Note)\n"
    ),
    # tests and migrations register nothing
    "proj/shop/tests/test_admin.py": (
        "from django.contrib import admin\nfrom django.db import models\n"
        "class Secret(models.Model): ...\nadmin.site.register(Secret)\n"
    ),
    "proj/shop/migrations/0001_initial.py": (
        "from django.contrib import admin\nadmin.site.register(Migrated)\n"
    ),
}


def project(tmp_path: Path, extra: dict[str, str] | None = None) -> StaticProject:
    write(tmp_path, {**PROJECT, **(extra or {})})
    return StaticProject(str(tmp_path), str(tmp_path), "proj.settings", "manage.py")


def named(urls: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {u["full_name"]: u for u in urls if u["full_name"]}


def test_the_default_site(tmp_path: Path) -> None:
    sp = project(tmp_path)
    assert {a["label"] for a in sp.apps()} >= {"store", "news"}  # labels from apps.py
    urls = sp.urls()
    site = urls[0]
    assert (site["route"], site["kind"], site["view"]) == (
        "/admin/",
        "include",
        "django.contrib.admin.site.urls",
    )
    n = named(urls)
    index = n["admin:index"]
    assert index["route"] == "/admin/" and index["kind"] == "admin"
    assert index["file"] == str(tmp_path / "proj" / "urls.py") and index["line"] == 7
    assert n["admin:view_on_site"]["route"] == "/admin/r/<path:content_type_id>/<path:object_id>/"
    # @admin.register: the ModelAdmin class
    order = n["admin:store_order_changelist"]
    assert order["route"] == "/admin/store/order/"
    assert order["view"] == "proj.shop.admin.OrderAdmin"
    assert (order["file"], order["line"]) == (str(tmp_path / "proj" / "shop" / "admin.py"), 7)
    assert order["app"] == "store" and order["namespaces"] == ["admin"]
    assert order["admin"] == {
        "site": "admin",
        "site_class": None,
        "action": "changelist",
        "model": "store.Order",
        "model_name": "order",
        "app_label": "store",
        "model_admin": "proj.shop.admin.OrderAdmin",
        "exact": True,
    }
    assert n["admin:store_order_change"]["route"] == "/admin/store/order/<path:object_id>/change/"
    assert n["admin:store_order_add"]["route"] == "/admin/store/order/add/"
    assert {"admin:store_order_delete", "admin:store_order_history"} <= n.keys()
    # site.register(Model, ModelAdmin): the class, defined elsewhere in the module
    customer = n["admin:store_customer_change"]
    assert customer["view"] == "proj.shop.admin.CustomerAdmin" and customer["line"] == 9
    # register([Model]) without a ModelAdmin: the call; Meta.app_label wins
    tag = n["admin:tags_tag_changelist"]
    assert tag["view"] == "django.contrib.admin.ModelAdmin" and tag["line"] == 12
    # a model in another module of the app, registered in a module admin.py imports
    cat = n["admin:store_catalogueversion_changelist"]
    assert cat["view"] == "proj.shop.admin_catalogue.CatalogueVersionAdmin"
    assert cat["file"] == str(tmp_path / "proj" / "shop" / "admin_catalogue.py")
    # `from .models import *` and `from django.contrib.admin import site`
    assert n["admin:news_post_changelist"]["route"] == "/admin/news/post/"
    # not an installed app: the label is the model's package — a guess
    note = n["admin:extra_note_changelist"]
    assert note["admin"]["exact"] is False
    applist = n["admin:app_list"]
    assert applist["route"] == "/admin/(?P<app_label>news|extra|store|tags)/"
    assert applist["regex"]
    # tests and migrations do not count
    assert not any("secret" in name or "migrated" in name for name in n)


def test_custom_sites(tmp_path: Path) -> None:
    n = named(project(tmp_path).urls())
    # OpsSite: the name is the default of its __init__; register() on the instance
    ops = n["ops:store_order_change"]
    assert ops["route"] == "/_ops/store/order/<path:object_id>/change/"
    assert ops["namespaces"] == ["ops"] and ops["app_names"] == ["admin"]
    assert ops["view"] == "proj.shop.admin.OrderAdmin"
    assert "ops:store_customer_changelist" not in n  # registered on the default site only
    index = n["ops:index"]
    assert index["view"] == "proj.sites.OpsSite" and index["admin"]["site_class"] == (
        "proj.sites.OpsSite"
    )
    assert (index["file"], index["line"]) == (str(tmp_path / "proj" / "sites.py"), 3)
    # AdminSite(name=…) in include(); @register(…, site=…)
    named_cat = n["named:store_catalogueversion_changelist"]
    assert named_cat["route"] == "/named/store/catalogueversion/"
    assert named_cat["view"] == "proj.shop.admin_catalogue.NamedCatalogueAdmin"
    # a REST framework router's urls are not an admin site
    assert not any(u["route"].startswith("/api/") and u["kind"] == "admin" for u in n.values())


def test_reverse_like_django(tmp_path: Path) -> None:
    urls = project(tmp_path).urls()
    # "admin:" is the application namespace of every site: the default instance first
    [m] = common.find_url_name(urls, "admin:store_order_changelist")
    assert m["route"] == "/admin/store/order/"
    [m] = common.find_url_name(urls, "ops:store_order_changelist")
    assert m["route"] == "/_ops/store/order/"
    # a site without a default instance: "admin:" finds it through the app namespace
    only_ops = [u for u in urls if u["namespaces"] == ["ops"]]
    assert [u["route"] for u in common.find_url_name(only_ops, "admin:index")] == ["/_ops/"]


def test_a_guessed_app_label_still_matches(tmp_path: Path) -> None:
    urls = project(tmp_path).urls()
    # the real label (say "notes") differs from the guess ("extra"): one Note → found
    [m] = common.find_url_name(urls, "admin:notes_note_change")
    assert m["full_name"] == "admin:extra_note_change" and m["name"] == "extra_note_change"
    assert common.match_url_name(urls, "admin:notes_note_change") == []
    # the namespaces still count
    assert common.find_url_name(urls, "other:notes_note_change") == []
    # two models of that name: no guess
    twice = [*urls, {**m, "admin": {**m["admin"], "model": "other.Note"}}]
    assert common.find_url_name(twice, "admin:notes_note_change") == []


def test_an_admin_config_with_a_default_site(tmp_path: Path) -> None:
    sp = project(
        tmp_path,
        {
            "proj/settings.py": SETTINGS.replace(
                "'django.contrib.admin'", "'proj.opsadmin.OpsAdminConfig'"
            ),
            "proj/opsadmin.py": (
                "from django.contrib.admin.apps import AdminConfig\n"
                "class OpsAdminConfig(AdminConfig):\n"
                "    default_site = 'proj.sites.OpsSite'\n"
            ),
        },
    )
    assert ("django.contrib.admin", "admin") in [(a["name"], a["label"]) for a in sp.apps()]
    urls = sp.urls()

    def routes(name: str) -> list[str]:
        return [u["route"] for u in urls if u["full_name"] == name]

    # admin.site is an OpsSite: named "ops" by its __init__, like the one on /_ops/
    assert routes("ops:index") == ["/admin/", "/_ops/"]
    assert routes("ops:store_customer_changelist") == ["/admin/store/customer/"]
    index = next(u for u in urls if u["full_name"] == "ops:index")
    assert index["view"] == "proj.sites.OpsSite" and index["line"] == 3


def test_hover_and_pane_rows(tmp_path: Path) -> None:
    n = named(project(tmp_path).urls())

    def shown(p: str | None) -> str:
        return Path(str(p)).relative_to(tmp_path).as_posix()

    text = present.url_hover(
        "admin:store_order_changelist",
        [n["admin:store_order_changelist"]],
        static=True,
        shown=shown,
    )
    assert text.startswith("**URL `admin:store_order_changelist`** → `/admin/store/order/`")
    assert "admin changelist of `store.Order` → `OrderAdmin`" in text
    assert "proj/shop/admin.py:7" in text and text.endswith(present.STATIC_NOTE)
    tag = present.url_hover("x", [n["admin:tags_tag_add"]], static=True, shown=shown)
    assert "admin add of `tags.Tag` → `ModelAdmin` (no own class)" in tag
    note = present.url_hover("x", [n["admin:extra_note_add"]], static=True, shown=shown)
    assert "— app label guessed" in note
    index = present.url_hover("admin:index", [n["ops:index"]], static=True, shown=shown)
    assert "admin site `ops`: index (`OpsSite`)" in index
    rows = {r["name"]: r for r in present.url_rows(n.values(), shown)}
    assert rows["admin:store_order_add"]["admin"] and rows["admin:store_order_add"]["can_open"]
    assert rows["admin:index"]["admin"] and not rows["admin:store_order_add"]["i18n"]


def test_go_to_definition_of_an_admin_url(tmp_path: Path) -> None:
    write(tmp_path, PROJECT)
    ctx, _window, _dj = start(tmp_path)
    text = 'reverse("admin:store_catalogueversion_changelist")\nreverse("admin:notes_note_add")\n'
    view = FakeView(text, path=tmp_path / "proj" / "views.py")
    [loc] = ctx.resolve(ctx.definitions[0](view, 12))
    assert (loc.path, loc.line) == (tmp_path / "proj" / "shop" / "admin_catalogue.py", 5)
    assert loc.title == (
        "admin:store_catalogueversion_changelist → proj.shop.admin_catalogue.CatalogueVersionAdmin"
    )
    # a label static mode could only guess: still found (one model of that name)
    [loc] = ctx.resolve(ctx.definitions[0](view, text.index("notes") + 2))
    assert loc.path == tmp_path / "proj" / "extra" / "admin.py"
    hover = ctx.resolve(ctx.hovers[0](view, 12))
    assert "admin changelist of `store.CatalogueVersion` → `CatalogueVersionAdmin`" in (
        hover.markdown
    )
