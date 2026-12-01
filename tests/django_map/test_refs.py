"""What a string at the caret means: a URL name or a template name (Python and template
language), and the view around a line."""

from __future__ import annotations

import pytest

from django_map.refs import Ref, enclosing_view, open_call, ref_at


def find(text: str, needle: str, *, syntax: str = "python") -> Ref | None:
    """The reference at the middle of ``needle`` (on the last line of ``text``)."""
    lines = text.split("\n")
    begin = len(text) - len(lines[-1])
    before = "\n".join(lines[:-1])
    pos = begin + lines[-1].index(needle) + len(needle) // 2
    return ref_at(lines[-1], begin, pos, syntax=syntax, before=before)


@pytest.mark.parametrize(
    "line",
    [
        'return redirect("blog:list")',
        "url = reverse('blog:list', args=[1])",
        'success_url = reverse_lazy("blog:list")',
        'resolve_url("blog:list")',
        'reverse(viewname="blog:list")',
        'django.urls.reverse("blog:list")',
        'HttpResponseRedirect(reverse("blog:list"))',
    ],
)
def test_url_names_in_python(line: str) -> None:
    ref = find(line, "blog:list")
    assert ref is not None and (ref.kind, ref.name) == ("url", "blog:list")
    assert line[ref.begin : ref.end] == "blog:list"


@pytest.mark.parametrize(
    ("line", "needle"),
    [
        ('redirect("/blog/list/")', "/blog/"),  # a path, not a name
        ('redirect("https://example.com")', "example"),
        ('redirect(to, "blog:list")', "blog:list"),  # not the first argument
        ('print("blog:list")', "blog:list"),
        ('"blog:list"', "blog:list"),
        ('reverse(name)  # "blog:list"', "blog:list"),
    ],
)
def test_not_url_names(line: str, needle: str) -> None:
    assert find(line, needle) is None


@pytest.mark.parametrize(
    "line",
    [
        'return render(request, "blog/list.html", {"x": 1})',
        "return TemplateResponse(request, 'blog/list.html')",
        'get_template("blog/list.html")',
        'loader.select_template(["blog/list.html", "x.html"])',
        'render_to_string("blog/list.html")',
        '    template_name = "blog/list.html"',
        'template_name: str = "blog/list.html"',
        'MyView.as_view(template_name="blog/list.html")',
        'template_name = ["other.html", "blog/list.html"]',
    ],
)
def test_template_names_in_python(line: str) -> None:
    ref = find(line, "blog/list.html")
    assert ref is not None and (ref.kind, ref.name) == ("template", "blog/list.html")


def test_a_call_over_several_lines() -> None:
    text = "return render(\n    request,\n    'blog/list.html',\n"
    lines = text.split("\n")
    line_no = 2
    begin = sum(len(x) + 1 for x in lines[:line_no])
    pos = text.index("blog/list") + 2
    ref = ref_at(lines[line_no], begin, pos, syntax="python", before="\n".join(lines[:line_no]))
    assert ref == Ref("template", "blog/list.html", text.index("blog/"), text.index("blog/") + 14)


def test_render_with_a_context_string_is_no_template() -> None:
    assert find('render(request, "blog/list.html", {"title": "Hi there"})', "Hi there") is None


@pytest.mark.parametrize(
    ("line", "needle", "kind"),
    [
        ("<a href=\"{% url 'blog:detail' post.pk %}\">", "blog:detail", "url"),
        ('{% url "home" as home_url %}', "home", "url"),
        ('{% extends "base.html" %}', "base.html", "template"),
        ("{%- include 'parts/nav.html' with x=1 %}", "parts/nav.html", "template"),
        ('{% import "macros.html" as m %}', "macros.html", "template"),
        ("<a href=\"{{ url('blog:detail', pk=1) }}\">", "blog:detail", "url"),
    ],
)
def test_template_language(line: str, needle: str, kind: str) -> None:
    ref = find(line, needle, syntax="html")
    assert ref is not None and (ref.kind, ref.name) == (kind, needle)


def test_template_language_ignores_other_strings() -> None:
    assert find('<a class="nav" href="/x">', "nav", syntax="html") is None
    assert find('{% extends var %}{% block "x.html" %}', "x.html", syntax="html") is None


def test_open_call() -> None:
    assert open_call("x = render(request, ") == ("render", "request, ")
    assert open_call("f(a)(") is None
    assert open_call("reverse(\n  ") == ("reverse", "\n  ")
    assert open_call("a = [render(") == ("render", "")
    assert open_call("a(b, ')', ") == ("a", "b, ')', ")
    assert open_call("x = 1") is None


def test_enclosing_view() -> None:
    source = (
        "from x import y\n"
        "\n"
        "@login_required\n"
        "def index(request):\n"
        "    return render(request, 'a/index.html')\n"
        "\n"
        "class Detail(DetailView):\n"
        "    template_name = 'a/detail.html'\n"
        "\n"
        "    def get_context_data(self):\n"
        "        return get_template('a/part.html')\n"
    )
    v = enclosing_view(source, 3)  # the decorator line belongs to the view
    assert v is not None and (v.qualname, v.kind, v.line) == ("index", "function", 4)
    assert v.templates == ("a/index.html",)
    v = enclosing_view(source, 11)
    assert v is not None and (v.qualname, v.kind) == ("Detail", "class")
    assert v.templates == ("a/detail.html", "a/part.html")
    assert enclosing_view(source, 1) is None
    assert enclosing_view("def (:", 1) is None
