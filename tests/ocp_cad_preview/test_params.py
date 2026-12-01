"""The CAD Parameters pane's pure part (``ocp_cad_preview/params.py``): which constants are
parameters, where their literals are, and replacing them (also with non-ASCII text)."""

from __future__ import annotations

import pytest

from ocp_cad_preview import params as P

SCRIPT = """import cadquery as cq
# żółć: offsets are characters, ast columns UTF-8 bytes
width = 80.0
length, height = 60, -4.5
chamfer = True
label = "Ał"
n: int = 3
_hidden = 1
size = width * 2
width = 10
big = 10**3
inf = float("inf")
if True:
    inner = 3
s = "é"; k = 7
nested = (1, 2)
"""


def test_the_parameters_of_a_script() -> None:
    found = P.find_parameters(SCRIPT)
    rows = [(p.name, p.kind, p.value, p.line, SCRIPT[p.begin : p.end]) for p in found]
    assert rows == [
        ("width", "float", 80.0, 3, "80.0"),
        ("length", "int", 60, 4, "60"),
        ("height", "float", -4.5, 4, "-4.5"),
        ("chamfer", "bool", True, 5, "True"),
        ("label", "str", "Ał", 6, '"Ał"'),
        ("n", "int", 3, 7, "3"),
        ("s", "str", "é", 15, '"é"'),
        ("k", "int", 7, 15, "7"),
    ]
    assert P.find_parameters("x = (\n") == []  # does not parse: none
    assert P.find_parameters("x = -True\n") == []
    assert P.find_parameters('x = "' + "a" * 2000 + '"\n') == []


def test_overrides_replace_the_literals_on_the_same_lines() -> None:
    found = P.find_parameters(SCRIPT)
    values = P.clean_overrides(
        found,
        {"width": 100, "height": "2", "label": 'B"x', "chamfer": False, "k": 7, "gone": 1},
    )
    assert values == {"width": 100.0, "height": 2.0, "label": 'B"x', "chamfer": False}
    out = P.apply_overrides(SCRIPT, found, values)
    lines = out.splitlines()
    assert len(lines) == len(SCRIPT.splitlines())
    assert lines[2] == "width = 100.0"
    assert lines[3] == "length, height = 60, 2.0"
    assert lines[4] == "chamfer = False"
    assert lines[5] == "label = 'B\"x'"
    assert lines[14] == 's = "é"; k = 7'
    ns: dict[str, object] = {}
    exec(compile(out.replace("import cadquery as cq\n", ""), "<t>", "exec"), ns)
    assert ns["label"] == 'B"x' and ns["size"] == 200.0
    # the edits for the tab come last first
    assert [e[2] for e in P.edits(found, values)] == ["'B\"x'", "False", "2.0", "100.0"]


@pytest.mark.parametrize(
    ("kind", "raw", "value"),
    [
        ("int", 3, 3),
        ("int", 3.0, 3),
        ("int", "12", 12),
        ("int", 3.5, None),
        ("int", True, None),
        ("int", "x", None),
        ("float", 2, 2.0),
        ("float", " 2.5 ", 2.5),
        ("float", "nan", None),
        ("float", False, None),
        ("bool", True, True),
        ("bool", "false", False),
        ("bool", 1, None),
        ("str", "a", "a"),
        ("str", 1, None),
        ("tuple", (1,), None),
    ],
)
def test_coerce(kind: str, raw: object, value: object) -> None:
    got = P.coerce(kind, raw)
    assert got == value and type(got) is type(value)


def test_code() -> None:
    assert P.code(2.0) == "2.0" and P.code(2.5) == "2.5" and P.code(1e20) == "1e+20"
    assert P.code(True) == "True" and P.code("a\nb") == "'a\\nb'" and P.code(-3) == "-3"


def test_offsets_with_crlf_and_unusual_line_breaks() -> None:
    text = 'import cadquery\r\n\x0c\r\nlabel = "a\u2028b"\r\nwidth = 5\r\n'
    found = P.find_parameters(text)
    assert [(p.name, text[p.begin : p.end]) for p in found] == [
        ("label", '"a\u2028b"'),
        ("width", "5"),
    ]
    out = P.apply_overrides(text, found, {"width": 6})
    assert out.endswith("width = 6\r\n")
