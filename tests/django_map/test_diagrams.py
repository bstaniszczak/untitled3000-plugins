"""Mermaid text of the model diagram and the migration graph, and the migrations that are
not applied."""

from __future__ import annotations

from typing import Any

from django_map import diagrams


def field(name: str, ftype: str, **kw: Any) -> dict[str, Any]:
    return {
        "name": name,
        "type": ftype,
        "pk": False,
        "null": False,
        "unique": False,
        "relation": None,
        **kw,
    }


def rel(kind: str, to: str, **kw: Any) -> dict[str, Any]:
    return {"kind": kind, "to": to, "through": None, "auto_through": kind == "m2m", **kw}


MODELS = [
    {
        "label": "shop",
        "models": [
            {
                "name": "Order",
                "label": "shop.Order",
                "file": "/p/shop/models.py",
                "line": 3,
                "fields": [
                    field("id", "BigAutoField", pk=True, unique=True),
                    field("customer", "ForeignKey", relation=rel("fk", "auth.User")),
                    field("note", "TextField", null=True),
                    field(
                        "products",
                        "ManyToManyField",
                        relation=rel(
                            "m2m", "shop.Product", through="shop.Item", auto_through=False
                        ),
                    ),
                    field("tags", "ManyToManyField", relation=rel("m2m", "shop.Tag")),
                    field(
                        "invoice",
                        "OneToOneField",
                        null=True,
                        unique=True,
                        relation=rel("o2o", "shop.Invoice"),
                    ),
                ],
            },
            {"name": "Base", "label": "shop.Base", "abstract": True, "fields": []},
            {
                "name": "Special",
                "label": "shop.Special",
                "proxy": True,
                "proxy_for": "shop.Order",
                "fields": [],
            },
        ],
    },
    {
        "label": "auth",
        "models": [
            {"name": "User", "label": "auth.User", "file": "/u.py", "line": 9, "fields": []}
        ],
    },
]


def test_er_diagram_of_one_app() -> None:
    d = diagrams.er_diagram(MODELS, "shop")
    lines = d.text.splitlines()
    assert lines[0] == "erDiagram"
    assert '  e_shop_Order["shop.Order"] {' in lines
    assert "    BigAutoField id PK, UK" not in lines  # a primary key is unique anyway
    assert "    BigAutoField id PK" in lines
    assert '    ForeignKey customer FK "fk auth.User"' in lines
    assert '    TextField note "null"' in lines
    assert '  e_auth_User ||--o{ e_shop_Order : "customer"' in lines
    assert '  e_shop_Order }o..o{ e_shop_Product : "products (through Item)"' in lines
    assert '  e_shop_Order }o--o{ e_shop_Tag : "tags"' in lines
    assert '  e_shop_Invoice |o--o| e_shop_Order : "invoice"' in lines
    assert '  e_shop_Order ||..|| e_shop_Special : "proxy"' in lines
    assert '  e_auth_User["auth.User"]' in lines  # another app's model, without fields
    assert "Base" not in d.text  # abstract
    assert d.nodes["e_shop_Order"] == {
        "file": "/p/shop/models.py",
        "line": 3,
        "label": "shop.Order",
    }
    assert d.nodes["e_auth_User"]["file"] == "/u.py"
    assert d.title == "Models of shop" and d.size == 2


def test_er_diagram_of_all_apps_and_odd_names() -> None:
    apps = [
        {
            "label": "x",
            "models": [
                {
                    "name": "A",
                    "label": "x.A",
                    "fields": [field("2nd", 'Weird"Field'), field("ok", "CharField")],
                }
            ],
        }
    ]
    d = diagrams.er_diagram(apps, None)
    assert d.title == "Models (all apps)"
    assert "    Weird_Field _2nd" in d.text.splitlines()


MIGRATIONS = [
    {
        "label": "blog",
        "migrations": [
            {
                "app": "blog",
                "name": "0001_initial",
                "parents": [],
                "replaces": [],
                "file": "/b1.py",
                "line": 6,
            },
            {
                "app": "blog",
                "name": "0001_squashed_0002_tags",
                "parents": [["auth", "0012_x"]],
                "replaces": [["blog", "0001_initial"], ["blog", "0002_tags"]],
            },
            {
                "app": "blog",
                "name": "0002_tags",
                "parents": [["blog", "0001_initial"], ["auth", "0012_x"]],
                "replaces": [],
            },
            {
                "app": "blog",
                "name": "0003_summary",
                "parents": [["blog", "0002_tags"]],
                "replaces": [],
            },
        ],
    },
    {
        "label": "auth",
        "migrations": [
            {
                "app": "auth",
                "name": "0012_x",
                "parents": [],
                "replaces": [],
                "file": "/a.py",
                "line": 1,
            }
        ],
    },
]


def test_migration_graph() -> None:
    d = diagrams.migration_graph(MIGRATIONS, "blog")
    lines = d.text.splitlines()
    assert lines[0] == "flowchart TB"
    assert '  m_blog__0001_squashed_0002_tags["0001_squashed_0002_tags (squashes 2)"]' in lines
    assert "  m_blog__0001_initial --> m_blog__0002_tags" in lines
    assert "  m_auth__0012_x --> m_blog__0002_tags" in lines
    assert "  m_blog__0001_squashed_0002_tags -. replaces .-> m_blog__0002_tags" in lines
    assert '  m_auth__0012_x["auth: 0012_x"]' in lines
    assert "  class m_auth__0012_x external" in lines
    assert "  class m_blog__0001_squashed_0002_tags squashed" in lines
    assert not any(" applied" in x or " pending" in x for x in lines if x.startswith("  class "))
    assert d.nodes["m_auth__0012_x"]["file"] == "/a.py"
    assert d.size == 4 and d.title == "Migrations of blog"


def test_migration_graph_with_the_applied_state() -> None:
    d = diagrams.migration_graph(MIGRATIONS, "blog", {("blog", "0001_squashed_0002_tags")})
    lines = d.text.splitlines()
    applied = (
        "  class m_blog__0001_initial,m_blog__0001_squashed_0002_tags,m_blog__0002_tags applied"
    )
    assert applied in lines
    assert "  class m_blog__0003_summary pending" in lines
    assert d.title.endswith("(applied state)")


def test_pending() -> None:
    assert diagrams.pending(MIGRATIONS, set()) == {
        "blog": ["0001_initial", "0002_tags", "0003_summary"],
        "auth": ["0012_x"],
    }
    # the replaced migrations applied one by one: the squash counts as applied too
    applied = {("blog", "0001_initial"), ("blog", "0002_tags"), ("auth", "0012_x")}
    assert diagrams.pending(MIGRATIONS, applied) == {"blog": ["0003_summary"]}
    # only the squash recorded
    assert diagrams.pending(MIGRATIONS, {("blog", "0001_squashed_0002_tags")}) == {
        "blog": ["0003_summary"],
        "auth": ["0012_x"],
    }
    # the replaced files are gone: the squash itself is listed
    gone = [{"label": "blog", "migrations": [MIGRATIONS[0]["migrations"][1]]}]
    assert diagrams.pending(gone, set()) == {"blog": ["0001_squashed_0002_tags"]}
