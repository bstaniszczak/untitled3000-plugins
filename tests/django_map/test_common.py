"""What both backends share: manage.py and the settings module, template references in
Python code, definitions and decorators, the URL name lookup, template names of files."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from django_map.django_map_backend import common


def test_find_manage_dir(tmp_path: Path) -> None:
    assert common.find_manage_dir(str(tmp_path)) is None
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "manage.py").write_text("")
    (tmp_path / "src" / "site").mkdir(parents=True)
    (tmp_path / "src" / "site" / "manage.py").write_text("")
    assert common.find_manage_dir(str(tmp_path)) == str(tmp_path / "src" / "site")
    (tmp_path / "manage.py").write_text("")
    assert common.find_manage_dir(str(tmp_path)) == str(tmp_path)
    assert common.find_manage_dir(str(tmp_path), "src") == str(tmp_path / "src")
    assert common.find_manage_dir(str(tmp_path), "missing") is None


def test_manage_py_too_deep(tmp_path: Path) -> None:
    (tmp_path / "a" / "b" / "c").mkdir(parents=True)
    (tmp_path / "a" / "b" / "c" / "manage.py").write_text("")
    assert common.find_manage_dir(str(tmp_path)) is None


@pytest.mark.parametrize(
    ("text", "module"),
    [
        ('os.environ.setdefault("DJANGO_SETTINGS_MODULE", "mysite.settings")', "mysite.settings"),
        ("os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'conf.dev')", "conf.dev"),
        ('os.environ["DJANGO_SETTINGS_MODULE"] = "a.b"', "a.b"),
        ('environ.setdefault("DJANGO_SETTINGS_MODULE", "x.y")\nif True:', "x.y"),  # broken
        ("import os\n", None),
        ('os.environ.setdefault("OTHER", "x")', None),
    ],
)
def test_settings_from_manage(text: str, module: str | None) -> None:
    assert common.settings_from_manage(text) == module


def test_settings_module_order(tmp_path: Path) -> None:
    (tmp_path / "manage.py").write_text(
        'os.environ.setdefault("DJANGO_SETTINGS_MODULE", "from_manage")'
    )
    env = {"DJANGO_SETTINGS_MODULE": "from_env"}
    assert common.settings_module(" own ", str(tmp_path), env) == ("own", "setting")
    assert common.settings_module("", str(tmp_path), env) == ("from_manage", "manage.py")
    (tmp_path / "manage.py").write_text("print()")
    assert common.settings_module("", str(tmp_path), env) == ("from_env", "environment")
    assert common.settings_module("", None, {}) == (None, "")


def test_template_refs() -> None:
    source = (
        "def index(request):\n"
        "    return render(request, 'a/index.html', {'title': 'x.y'})\n"
        "\n"
        "class V(TemplateView):\n"
        "    template_name = ['a/one.html', 'a/two.txt']\n"
        "\n"
        "    def get(self):\n"
        "        return TemplateResponse(self.request, 'a/three.html')\n"
        "\n"
        "urlpatterns = [path('', V.as_view(template_name='a/four.html'))]\n"
        "x = get_template('no spaces allowed.html')\n"
    )
    refs = [(r["name"], r["line"], r["via"], r["scope"]) for r in common.template_refs(source)]
    assert refs == [
        ("a/index.html", 2, "render", "index"),
        ("a/one.html", 5, "template_name", "V"),
        ("a/two.txt", 5, "template_name", "V"),
        ("a/three.html", 8, "TemplateResponse", "V.get"),
        ("a/four.html", 10, "template_name=", ""),
    ]
    assert common.template_refs("def (") == []


def test_definitions_and_decorators() -> None:
    source = (
        "@login_required\n"
        "@cache_page(60 * 15)\n"
        "def index(request):\n"
        "    pass\n"
        "\n"
        "class A:\n"
        "    @method_decorator(csrf_exempt)\n"
        "    def post(self):\n"
        "        pass\n"
    )
    assert common.definitions(source) == {"index": 3, "A": 6, "A.post": 8}
    assert common.decorators(source, "index") == ["login_required", "cache_page(60 * 15)"]
    assert common.decorators(source, "A.post") == ["method_decorator(csrf_exempt)"]
    assert common.decorators(source, "A") == []
    assert common.decorators(source, "missing") == []


URLS = [
    {"name": "list", "namespaces": ["blog"], "app_names": ["blog"], "route": "/blog/"},
    {"name": "list", "namespaces": ["old"], "app_names": ["blog"], "route": "/old/"},
    {"name": "list", "namespaces": [], "app_names": [], "route": "/"},
    {"name": "post", "namespaces": ["blog", "api"], "app_names": ["blog", "api"], "route": "/a/"},
    {"name": "post", "namespaces": ["old", "api"], "app_names": ["blog", "api"], "route": "/o/"},
    {"name": "x", "namespaces": ["v1"], "app_names": ["shop"], "route": "/v1/"},
    {"name": "x", "namespaces": ["v2"], "app_names": ["shop"], "route": "/v2/"},
]


@pytest.mark.parametrize(
    ("name", "routes"),
    [
        ("list", ["/"]),
        ("blog:list", ["/blog/"]),  # the app's default instance
        ("old:list", ["/old/"]),
        ("blog:api:post", ["/a/"]),
        ("old:api:post", ["/o/"]),
        ("shop:x", ["/v1/", "/v2/"]),  # no default instance: every instance
        ("v2:x", ["/v2/"]),
        ("nope", []),
        ("blog:nope", []),
    ],
)
def test_match_url_name(name: str, routes: list[str]) -> None:
    assert [u["route"] for u in common.match_url_name(URLS, name)] == routes


def test_full_name() -> None:
    assert common.full_name({"name": "a", "namespaces": ["x", "y"]}) == "x:y:a"
    assert common.full_name({"name": None, "namespaces": ["x"]}) is None


def test_template_name_for(tmp_path: Path) -> None:
    dirs = [str(tmp_path / "templates"), str(tmp_path / "blog" / "templates")]
    f = tmp_path / "blog" / "templates" / "blog" / "list.html"
    assert common.template_name_for(str(f), dirs) == "blog/list.html"
    assert common.template_name_for(str(tmp_path / "x.html"), dirs) is None
    if os.name == "nt":
        assert common.template_name_for(str(f).upper(), dirs) == "BLOG/LIST.HTML"


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("a/b.html", True),
        ("b.txt", True),
        ("blog/", False),
        ("no dot", False),
        ("/abs/x.html", False),
        ("https://x.y/a.html", False),
        ("", False),
        (3, False),
    ],
)
def test_looks_like_template(value: object, ok: bool) -> None:
    assert common.looks_like_template(value) is ok


def test_python_files_skip_environments(tmp_path: Path) -> None:
    for rel in ["a.py", "pkg/b.py", ".venv/lib/c.py", "node_modules/d.py", "x.egg-info/e.py"]:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("")
    found = sorted(
        Path(p).relative_to(tmp_path).as_posix() for p in common.python_files(str(tmp_path))
    )
    assert found == ["a.py", "pkg/b.py"]
