# Changelog — Assembly View (`asm_view`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `asm_view/vX.Y.Z`.

## [Unreleased]

## [0.2.0] - 2026-12-02

### Security
- `compile_commands.json` is used only when the editor trusts the file's folder
  (`ctx.is_trusted`, Untitled 3000 0.6.0); otherwise (or on an editor without trust) only
  `asm_view.cflags` apply and the pane says so.
- A separate value after `-D` / `-U` / `-target` and any path starting with `@` are dropped
  (GCC / clang expand `@file` response files anywhere in the arguments, relative to the
  source's folder, which a repository could use to inject `-fplugin=` / `-wrapper` / `-B`);
  the values are passed joined (`-DX`, `-UX`, `--target=X`, `-I<absolute>`) and a compile
  with any argument starting with `@` is refused.
- `-ftemplate-depth=`, `-fconstexpr-depth=` and `-fconstexpr-steps=` are no longer taken
  from the database; it is read up to 16 MB (was 256 MB).
- The C / C++ compiler process is capped at 4 GB (Windows Job Object, Linux `RLIMIT_AS`).
- The database is searched up to the project folder only; without a project, in the
  file's own folder (and its `build/`), no longer up to the drive root.

## [0.1.1] - 2026-12-02

### Security
- `-m…` flags from `compile_commands.json` are kept only from a fixed list of target flags
  for x86, ARM, RISC-V and Xtensa (with their `-mno-…` forms); `-mllvm` / `-Xclang` /
  `-Xassembler` … are dropped together with their argument.
- Programs are looked up as full paths in PATH's absolute folders only, never the current
  folder; on Windows only `.exe` / `.com` run (a `.bat` / `.cmd` compiler shim is not
  found), and the process tree is stopped with `%SYSTEMROOT%\System32\taskkill.exe`.
- The settings that name programs or flags (`cc`, `cxx`, `cflags`, `rustc`, `go`) are marked
  `"scope": "machine"` (Untitled 3000 0.6.0 holds them back from an untrusted folder by
  itself; the plugin still reads them from the user settings only).

### Changed
- `compile_commands.json` is parsed again only when it changes (up to 256 MB); running
  compiles are stopped when the plugin stops.

## [0.1.0] - 2026-12-02

The first version. Needs Untitled 3000 0.5.0 (plugin API 1.3).

### Added

- An **Assembly** preview for `.c`, `.cc`, `.cpp`, `.cxx`, `.rs` and `.go` tabs (*View:
  Toggle Side-by-Side Preview*, or **Assembly: Show Side by Side**): the buffer — unsaved
  text too — compiled in a worker thread after each pause in typing. One compile per tab:
  a newer one stops the stale one (its processes are killed); the output is read as it
  streams, up to 8 MB.
- Instructions know their source line (`.loc` for C / C++ / Rust, Go's `(file:line)`):
  coloured by line, the caret's line lights up its instructions, hovering an instruction
  lights up its line in the editor, a click jumps there. Lines from headers are dimmed.
- Only the code: text sections without directives and the assembler's own labels;
  functions and basic-block labels stay. C++ and Rust names demangled (c++filt,
  rustfilt).
- Per tab: `-O0` … `-Os` and Intel / AT&T syntax (x86).
- C / C++: the compiler of the user settings (`asm_view.cc` / `cxx`), else the compiler of
  the nearest `compile_commands.json` entry only when it is a known compiler (gcc, clang,
  cc … with an optional target prefix and version) that PATH resolves to the same file,
  else clang, gcc or cc from PATH. The database contributes an allow-list of flags only
  (include paths, defines, standard, target, `-m…`, codegen `-f…`); plugins, response
  files, `-B`, `-specs=`, `-wrapper` and flags that write files are dropped. Cross
  compilers such as ESP-IDF's xtensa-esp32-elf-gcc show their target's assembly. Rust:
  `rustc --crate-type lib --emit asm` on the file. Go: `go build -gcflags=-S`, without cgo
  and 1.5 s later after typing than other languages (a save compiles at once).
- The settings that name programs or flags (`cc`, `cxx`, `cflags`, `rustc`, `go`) are read
  from the user settings only; a project's values for them are ignored (said once).
- Compile errors in the pane; for Rust and Go (no language server) also as diagnostics.

[0.2.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/asm_view/v0.2.0
[0.1.1]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/asm_view/v0.1.1
[0.1.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/asm_view/v0.1.0
