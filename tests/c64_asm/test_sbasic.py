"""Structured BASIC (``c64_asm.sbasic``): labels and every jump, names, constants,
comments, continuation, packing, the block constructs, the source map and the problems."""

from __future__ import annotations

from c64_asm import basic, sbasic


def listing(text: str, **kw: object) -> list[str]:
    out = sbasic.compile_text(text, **kw)  # type: ignore[arg-type]
    assert out.ok, out.problems
    prg, program = basic.tokenize(out.text)
    assert prg is not None, program.problems
    return out.text.splitlines()


def problems(text: str) -> list[tuple[int, str]]:
    return [(p.line, p.message) for p in sbasic.compile_text(text).problems]


def test_labels_and_every_jump() -> None:
    text = (
        "start:\n  print 1\nagain:\n  goto start\n  gosub sub\n  if a then again\n"
        "  on k goto start, again, sub\n  on k gosub sub\n  go to start\n  run start\n"
        "sub:\n  return\n"
    )
    assert listing(text) == [
        "10 print 1",
        "20 goto 10",
        "30 gosub 60:if a then 20",
        "40 on k goto 10,20,60:on k gosub 60:go to 10",
        "50 run 10",
        "60 return",
    ]


def test_jumps_exact() -> None:
    text = "top:\nprint 1\ngoto top\nif a then top\non k gosub top, sub\nsub:\nreturn\n"
    assert listing(text) == [
        "10 print 1:goto 10",
        "20 if a then 10",
        "30 on k gosub 10,40",
        "40 return",
    ]
    out = sbasic.compile_text(text)
    assert out.labels == {"top": 10, "sub": 40}
    assert out.label_lines == {"top": 0, "sub": 5}
    assert [r.label for r in out.refs] == ["top", "top", "top", "sub"]


def test_label_problems() -> None:
    assert problems("goto nowhere\n") == [(0, "there is no label nowhere")]
    assert (1, "label a again (first on line 1)") in problems("a:\na:\nprint\n")
    assert problems("goto 100\n")[0][1].startswith("no line numbers in structured BASIC")
    assert problems("restore x\n")[0][1].startswith("RESTORE in BASIC V2 takes no line")
    assert problems("loop\n")[0][1] == "LOOP without DO / WHILE"
    assert "END IF" in problems("if a then\nprint\n")[0][1]
    assert problems("x = top\ntop:\nend\n")[0][1] == "top is a label, not a value"


def test_names() -> None:
    text = (
        'score = 1\nscreen = 2\nplayer_name$ = "x"\ntotal = score + screen\n'
        "for i = 1 to 2\nnext i\n"
    )
    lines = listing(text)
    out = sbasic.compile_text(text)
    assert out.names["i"] == "i"  # short names stay
    codes = {out.names[n] for n in ("score", "screen", "player_name", "total")}
    assert len(codes) == 4 and not codes & {"to", "if", "or", "on", "fn", "go", "st", "ti"}
    assert out.names["score"] == "sc" and out.names["screen"] == "sr"
    assert out.basic_name("player_name$") == out.names["player_name"] + "$"
    assert lines[0].startswith("10 sc=1:sr=2:")
    # names are case-insensitive, keywords too
    assert listing("Score = 1\nPRINT SCORE\n") == ["10 sc=1:print sc"]
    # keywords inside names are no problem: the names are replaced
    assert "fo" in sbasic.compile_text("fort = 1\nprint fort\n").names["fort"]


def test_many_names_stay_unique() -> None:
    names = [f"value{k}" for k in range(300)]
    mapping = sbasic.map_names(names)
    assert len(set(mapping.values())) == 300
    assert all(len(c) <= 2 and c[0].isalpha() for c in mapping.values())


def test_system_names_are_kept() -> None:
    out = sbasic.compile_text("t = ti\nprint ti$, st\ntime = 1\n")
    assert out.text.splitlines()[0] == "10 t=ti:print ti$,st:tm=1"


def test_constants_hex_and_binary() -> None:
    text = (
        'const BORDER = $d020\nconst NAME = "c64"\nconst DOWN = -1\n'
        "poke BORDER, %101\nprint NAME; DOWN\n"
    )
    assert listing(text) == ['10 poke 53280,5:print"c64";-1']
    assert problems("const x = y\n")[0][1] == "const NAME = a number or a string"


def test_comments_rem_and_continuation() -> None:
    text = '\' a comment\nprint 1 \' after\nrem kept\nprint "it\'s" + \\\n  "x"\n'
    assert listing(text) == ["10 print 1:rem kept", '20 print"it\'s"+"x"']
    assert listing(text, strip_rem=True) == ['10 print 1:print"it\'s"+"x"']


def test_data_is_kept_as_written() -> None:
    assert listing('data 1, 2, "a:b", Hello\nread x\n') == ['10 data 1, 2, "a:b", Hello:read x']


def test_packing_rules() -> None:
    text = "a = 1\nb = 2\nif a then b = 3\nc = 4\ngoto skip\nd = 5\nskip:\ne = 6\nreturn\nf = 7\n"
    assert listing(text) == [
        "10 a=1:b=2:if a then b=3",  # nothing after an IF line
        "20 c=4:goto 40",
        "30 d=5",  # after GOTO: a new line
        "40 e=6:return",
        "50 f=7",
    ]
    assert listing(text, pack=False)[:3] == ["10 a=1", "20 b=2", "30 if a then b=3"]


def test_packing_stays_within_80_characters() -> None:
    text = "".join(f'print "{"x" * 20}"\n' for _ in range(10))
    lines = listing(text)
    assert len(lines) > 2
    assert all(len(ln) <= 80 for ln in lines)


def test_start_and_step() -> None:
    assert listing("a:\nprint\ngoto a\n", start=100, step=5) == ["100 print:goto 100"]
    assert listing("print 1\nif a then\nprint 2\nend if\n", start=1000, step=1)[0].startswith(
        "1000"
    )


def test_too_many_lines() -> None:
    text = "".join(f"x{k}:\nprint {k}\n" for k in range(70))
    assert any("over 63999" in m for _, m in problems_with(text, start=63000, step=100))


def problems_with(text: str, **kw: object) -> list[tuple[int, str]]:
    return [(p.line, p.message) for p in sbasic.compile_text(text, **kw).problems]  # type: ignore[arg-type]


def test_block_if_else() -> None:
    text = (
        "if a > 1 then\n  print 1\nelseif a = 1 then\n  print 2\nelse\n  print 3\nend if\nprint 4\n"
    )
    assert listing(text) == [
        "10 if(a>1)=0 then 30",
        "20 print 1:goto 60",
        "30 if(a=1)=0 then 50",
        "40 print 2:goto 60",
        "50 print 3",
        "60 print 4",
    ]


def test_no_jump_after_a_branch_that_leaves() -> None:
    text = "if a then\n  goto top\nelse\n  print 1\nend if\ntop:\nend\n"
    assert listing(text) == ["10 if(a)=0 then 30", "20 goto 40", "30 print 1", "40 end"]
    # under an IF, or with a label before the ELSE, the jump stays
    text = "if a then\n  if b then goto top\nelse\n  print 1\nend if\ntop:\nend\n"
    assert listing(text)[1] == "20 if b then goto 50"
    assert listing(text)[2] == "30 goto 50"


def test_block_if_without_else() -> None:
    assert listing("if x then\n  print 1\nendif\nprint 2\n") == [
        "10 if(x)=0 then 30",
        "20 print 1",
        "30 print 2",
    ]


def test_loops() -> None:
    assert listing("i = 0\ndo while i < 3\n  i = i + 1\nloop\nprint i\n") == [
        "10 i=0",
        "20 if(i<3)=0 then 40",
        "30 i=i+1:goto 20",
        "40 print i",
    ]
    assert listing("do\n  n = n + 1\nloop until n >= 6\n") == ["10 n=n+1:if(n>=6)=0 then 10"]
    assert listing('do until k$ <> ""\n  get k$\nloop\n') == [
        '10 if k$<>""then 30',
        "20 get k$:goto 10",
        "30 end",  # a label at the very end lands on an END
    ]
    assert listing("while n > 0\n  n = n - 1\n  if n = 2 then exit while\nwend\n") == [
        "10 if(n>0)=0 then 40",
        "20 n=n-1:if n=2 then goto 40",
        "30 goto 10",
        "40 end",
    ]
    assert listing("do\n  exit do\nloop while 1\nprint\n") == [
        "10 goto 30",
        "20 if 1 then 10",
        "30 print",
    ]


def test_loop_problems() -> None:
    assert problems("do\nwend\n")[0][1] == "WHILE ends with WEND, DO with LOOP"
    assert problems("exit do\n")[0][1] == "EXIT outside DO … LOOP / WHILE … WEND"
    assert problems("else\n")[0][1].startswith("ELSE without IF")


def test_source_map() -> None:
    text = "' head\nstart:\n  a = 1\n  b = 2\n\n  if a then\n    print a\n  end if\n  goto start\n"
    out = sbasic.compile_text(text)
    assert out.text.splitlines() == ["10 a=1:b=2:if(a)=0 then 30", "20 print a", "30 goto 10"]
    assert out.by_source == {2: 10, 3: 10, 5: 10, 6: 20, 8: 30}
    assert out.source_of(20) == 6 and out.source_of(99) is None
    gl = out.lines[0]
    assert [line for _, _, line in gl.parts] == [2, 3, 5]
    assert gl.text[gl.parts[1][0] - 3 : gl.parts[1][1] - 3] == "b=2"


def test_problems_of_the_listing_map_back() -> None:
    out = sbasic.compile_text('print 1\nprint "{nope}"\n')
    assert any(p.line == 1 and "unknown control code" in p.message for p in out.problems)
    long = sbasic.compile_text("print " + '"' + "x" * 100 + '"\n')
    assert any(p.code == "screen" and p.line == 0 for p in long.problems)


def test_used_before_assigned() -> None:
    text = (
        "print score\nscore = 1\ninput name$\nprint name$\n"
        "for i = 1 to 2: next i\ndim a(3)\nprint a(1)\n"
    )
    warned = [m for _, m in problems(text)]
    assert warned == ["score is used before it gets a value (it starts as 0)"]
    assert problems("def fn sq(x) = x * x\nprint fn sq(2)\n") == []


def test_pieces() -> None:
    text = 'top: print "{red}hi" ; score \' c\nrem note\ndata 1,2\n'
    kinds = {(line, text.splitlines()[line][a:b], kind) for line, a, b, kind in sbasic.pieces(text)}
    assert (0, "top", "label") in kinds and (0, "print", "keyword") in kinds
    assert (0, "{red}", "control") in kinds and (0, "score", "variable") in kinds
    assert (0, "' c", "comment") in kinds and (1, " note", "comment") in kinds
    assert (2, " 1,2", "data") in kinds
