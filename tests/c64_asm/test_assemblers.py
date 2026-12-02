"""Choosing the assembler, its command line and messages, and VICE's command line."""

from __future__ import annotations

from pathlib import Path

import pytest

from c64_asm import assemblers as asm

WHICH = {"acme": "/bin/acme", "64tass": "/bin/64tass", "java": "/bin/java"}


@pytest.mark.parametrize(
    ("text", "which", "want"),
    [
        ('!to "x.prg", cbm\n', {}, "acme"),
        ("  !byte 1\n", {}, "acme"),
        ("BasicUpstart2(start)\n", {}, "kickass"),
        ("// hello\nlda #1\n", {}, "kickass"),
        ('  .cpu "6502"\n', {}, "64tass"),
        ("lda #1\n", {"64tass": "/bin/64tass"}, "64tass"),
        ("lda #1\n", {}, None),
    ],
)
def test_detect(text: str, which: dict, want: str | None) -> None:
    assert asm.detect(text, asm.Settings(), which) == want
    assert asm.detect(text, asm.Settings(assembler="kickass"), which) == "kickass"


def test_plans(tmp_path: Path) -> None:
    src = tmp_path / "game.asm"
    b = asm.plan("acme", src, asm.Settings(extra=["-DX=1"]), WHICH)
    assert isinstance(b, asm.Build) and b.prg == tmp_path / "build" / "game.prg"
    assert b.argv == [
        "/bin/acme",
        "--format",
        "cbm",
        "--outfile",
        str(b.prg),
        "--vicelabels",
        str(b.labels),
        "--symbollist",
        str(tmp_path / "build" / "game.sym"),
        "--report",
        str(b.listing),
        "-DX=1",
        str(src),
    ]
    b = asm.plan("64tass", src, asm.Settings(output_dir=str(tmp_path / "out")), WHICH)
    assert isinstance(b, asm.Build) and b.prg == tmp_path / "out" / "game.prg"
    assert "--cbm-prg" in b.argv and "--vice-labels" in b.argv
    assert (
        asm.plan("kickass", src, asm.Settings(), WHICH)
        == "KickAssembler needs its jar (setting c64_asm.kickass_jar)"
    )
    jar = str(tmp_path / "KickAss.jar")
    b = asm.plan("kickass", src, asm.Settings(kickass_jar=jar), WHICH)
    assert isinstance(b, asm.Build) and b.argv[:4] == ["/bin/java", "-jar", jar, str(src)]
    # the build runs in the source's folder: a relative jar would be the repository's
    relative = asm.plan("kickass", src, asm.Settings(kickass_jar="KickAss.jar"), WHICH)
    assert relative == "c64_asm.kickass_jar must be a full path: KickAss.jar"
    assert asm.plan("acme", src, asm.Settings(), {}).startswith("ACME not found")  # type: ignore[union-attr]


def test_messages() -> None:
    acme = (
        "Error - File game.asm, line 12 (Zone <untitled>): Value not defined (foo).\n"
        "Warning - File lib/x.asm, line 3: Label name starts with a shift-space character.\n"
        "Serious error - File game.asm, line 1 (Zone <untitled>): Cannot open input file.\n"
        "Warning - File game.asm, line 1 (Zone <untitled>): Output file already chosen.\n"
    )
    assert asm.parse_messages("acme", acme) == [
        asm.Message("game.asm", 12, 0, "error", "Value not defined (foo)."),
        asm.Message(
            "lib/x.asm", 3, 0, "warning", "Label name starts with a shift-space character."
        ),
        asm.Message("game.asm", 1, 0, "error", "Cannot open input file."),
    ]
    tass = "game.asm:7:9: error: not defined symbol 'foo'\ngame.asm:2:1: warning: unused\n"
    assert [m.line for m in asm.parse_messages("64tass", tass)] == [7, 2]
    kick = "Error: Unknown symbol 'foo'\nat line 5, column 9 in game.asm\n\n"
    assert asm.parse_messages("kickass", kick) == [
        asm.Message("game.asm", 5, 9, "error", "Unknown symbol 'foo'")
    ]


def test_vice_argv(tmp_path: Path) -> None:
    prg, labels = tmp_path / "g.prg", tmp_path / "g.vs"
    base = ["/v/x64sc", "-autostartprgmode", "1", "+warp", "+autostart-warp"]  # 100 % speed
    assert asm.vice_argv("/v/x64sc", prg, labels, []) == [*base, str(prg)]
    labels.write_text("al C:0810 .start\n")
    got = asm.vice_argv("/v/x64sc", prg, labels, ["-warp"])  # the user's arguments come after
    assert got == [*base, "-warp", "-moncommands", str(labels), str(prg)]


@pytest.mark.parametrize(
    "value",
    ["/etc", "C:\\Windows", "C:out", "\\\\server\\share", "\\out", "..", "../out", "a/../../x", ""],
)
def test_a_project_output_dir_stays_in_the_source_folder(tmp_path: Path, value: str) -> None:
    src = tmp_path / "proj" / "game.asm"
    assert asm.output_folder(src, value, any_folder=False) is None


@pytest.mark.parametrize(("value", "want"), [("build", "build"), ("a/../out", "a/../out"),
                                             ("out/prg", "out/prg"), (".", ".")])  # fmt: skip
def test_relative_output_dirs_inside(tmp_path: Path, value: str, want: str) -> None:
    src = tmp_path / "game.asm"
    assert asm.output_folder(src, value, any_folder=False) == tmp_path / want


def test_a_symbolic_link_out_of_the_folder_is_refused(tmp_path: Path) -> None:
    proj, elsewhere = tmp_path / "proj", tmp_path / "elsewhere"
    proj.mkdir()
    elsewhere.mkdir()
    try:
        (proj / "build").symlink_to(elsewhere, target_is_directory=True)
        (proj / "dangling").symlink_to(tmp_path / "missing", target_is_directory=True)
    except OSError:
        pytest.skip("no symbolic links here (Windows without the right)")
    src = proj / "game.asm"
    assert asm.output_folder(src, "build", any_folder=False) is None
    assert asm.output_folder(src, "dangling/x", any_folder=False) is None
    # the user's own setting may name any folder
    assert asm.output_folder(src, "build", any_folder=True) == proj / "build"
    assert asm.output_folder(src, str(elsewhere), any_folder=True) == elsewhere
    (proj / "inner").mkdir()
    (proj / "ok").symlink_to(proj / "inner", target_is_directory=True)
    assert asm.output_folder(src, "ok", any_folder=False) == proj / "ok"


def test_linked(tmp_path: Path) -> None:
    (tmp_path / "real.prg").write_bytes(b"")
    try:
        (tmp_path / "game.prg").symlink_to(tmp_path / "real.prg")
    except OSError:
        pytest.skip("no symbolic links here (Windows without the right)")
    paths = [tmp_path / "game.prg", tmp_path / "real.prg", tmp_path / "none.vs", None]
    assert asm.linked(paths) == [tmp_path / "game.prg"]


def exe(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / name
    f.write_text("")
    f.chmod(0o755)
    return f


def test_find_program_searches_absolute_path_folders_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    bin_dir = tmp_path / "bin"
    tool = exe(bin_dir, "acme")
    exe(tmp_path / "repo", "acme")  # the source's folder: never picked
    monkeypatch.chdir(tmp_path / "repo")
    path = os.pathsep.join(["", ".", "repo", str(bin_dir)])
    assert asm.find_program("acme", path, windows=False) == str(tool)
    assert asm.find_program("acme", os.pathsep.join(["", ".", "repo"]), windows=False) is None
    assert asm.find_program("missing", str(bin_dir), windows=False) is None
    assert asm.find_program("", str(bin_dir), windows=False) is None
    # a name with a folder must be absolute
    assert asm.find_program(str(tool), "", windows=False) == str(tool)
    assert asm.find_program("./acme", str(bin_dir), windows=False) is None
    assert asm.find_program("repo/acme", str(bin_dir), windows=False) is None


def test_find_program_needs_the_executable_bit(tmp_path: Path) -> None:
    import os

    if os.name == "nt":
        pytest.skip("no executable bit on Windows")
    f = tmp_path / "acme"
    f.write_text("")
    f.chmod(0o644)
    assert asm.find_program("acme", str(tmp_path), windows=False) is None


def test_find_program_on_windows(tmp_path: Path) -> None:
    """Windows: .exe / .com only (a .bat goes through cmd.exe), names with a folder must be
    absolute (with a drive or UNC), PATH entries quoted or not."""
    import os

    bin_dir = tmp_path / "VICE" / "bin"
    x64 = exe(bin_dir, "x64sc.exe")
    exe(bin_dir, "c1541.bat")
    exe(bin_dir, "java.com")
    path = os.pathsep.join(["", ".", "relative", f'"{bin_dir}"'])
    assert asm.find_program("x64sc", path, windows=True) == str(x64)
    assert asm.find_program("x64sc.exe", path, windows=True) == str(x64)
    assert asm.find_program("java", path, windows=True) == str(bin_dir / "java.com")
    assert asm.find_program("c1541", path, windows=True) is None  # .bat: not run
    assert asm.find_program("c1541.bat", path, windows=True) is None
    assert asm.find_program("bin\\x64sc", path, windows=True) is None  # relative
    assert asm.find_program(".\\x64sc.exe", path, windows=True) is None
    assert asm.find_program("C:x64sc.exe", path, windows=True) is None  # drive-relative
    if os.name == "nt":  # a real absolute Windows path
        assert asm.find_program(str(bin_dir / "x64sc"), "", windows=True) == str(x64)


def test_acme_names_the_symbol_list_itself(tmp_path: Path) -> None:
    """A source's !sl / !symbollist would write wherever it says: --symbollist takes the
    name first, and the file is checked for symbolic links like the other outputs."""
    src = tmp_path / "game.asm"
    b = asm.plan("acme", src, asm.Settings(), WHICH)
    assert isinstance(b, asm.Build)
    sym = tmp_path / "build" / "game.sym"
    assert b.symbols == sym and b.argv[b.argv.index("--symbollist") + 1] == str(sym)
    k = asm.plan("64tass", src, asm.Settings(), WHICH)
    assert isinstance(k, asm.Build) and k.symbols is None and "--symbollist" not in k.argv
    out = "Warning - File game.asm, line 2 (Zone <untitled>): Label dump file already chosen."
    assert asm.parse_messages("acme", out) == []
    out = "Warning - File game.asm, line 2 (Zone <untitled>): Symbol list file already chosen."
    assert asm.parse_messages("acme", out) == []
