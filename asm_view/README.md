# Assembly View (`asm_view`)

![A C file next to its assembly (clang -O2 on arm64): the caret on line 6 lights up the instructions of the loop the compiler turned into a formula](docs/images/overview.png)

The assembly a **C**, **C++**, **Rust** or **Go** file compiles to, next to the source and
updated as you type, with every instruction tied to its source line: a local take on the
compiler-explorer idea, with your compilers and your project's flags.

Needs Untitled 3000 **0.5.0** or later (plugin API 1.3).

## Getting set up

- **Editor**: Untitled 3000 0.5.0 or later (plugin API 1.3), on Windows, macOS or Linux.
- **A compiler for the language**, on PATH or named in the settings below:
  - C / C++: clang or gcc — macOS: `xcode-select --install`; Windows: LLVM
    (`winget install LLVM.LLVM`, the same install the editor's clangd uses) or MinGW;
    Linux: `clang` or `gcc` from the distribution.
  - Rust: `rustc` from [rustup](https://rustup.rs/).
  - Go: the [Go toolchain](https://go.dev/dl/).
  - Demangling (optional): `c++filt` (comes with the compilers), `rustfilt`
    (`cargo install rustfilt`).
- **First steps**: open a `.c`, `.cpp`, `.rs` or `.go` file and run **Assembly: Show Side by
  Side**; move the caret to see its instructions light up. The plugin binds no keys of its
  own (*View: Toggle Side-by-Side Preview*, Ctrl+K Ctrl+Shift+V, works too).

## Using it

Open a `.c` / `.cc` / `.cpp` / `.cxx`, `.rs` or `.go` file and run **Assembly: Show Side by
Side** (or *View: Toggle Side-by-Side Preview*, Ctrl+K Ctrl+Shift+V, and pick *Assembly*
when several previews apply).

- The buffer is compiled after each pause in typing (unsaved text too), in a worker thread;
  the pane shows the compiler and the time it took, or the compiler's errors.
- **Source ↔ assembly**: instructions are coloured by their source line. The caret's line
  lights up its instructions (and scrolls to them); hovering an instruction lights up its
  line in the editor; a click puts the caret there. Instructions from other files (inlined
  from headers) are dimmed.
- **Per tab**: the optimisation level (`-O0`, `-O1`, `-O2`, `-O3`, `-Os`) and Intel / AT&T
  syntax (shown for x86 targets only).
- Only code is shown: text sections, without directives and the assembler's own labels.
  Function and basic-block labels stay; C++ / Rust names are demangled.

## Languages

![A C++ file with std::accumulate and its unrolled loop (clang++ -O2); instructions from the standard library headers are dimmed](docs/images/cpp.png)

| | Compiler | Notes |
|---|---|---|
| C / C++ | `asm_view.cc` / `asm_view.cxx` from your user settings, else the compiler of the nearest `compile_commands.json` entry when it passes the check below, else `clang` / `gcc` / `cc` (`clang++` / `g++` / `c++`) from PATH | flags from `compile_commands.json` (see below); the source goes in on stdin with the file's folder on the include path |
| Rust | `rustc --crate-type lib --emit asm` | a single file, no Cargo dependencies; code that is neither `pub` nor used is optimised away |
| Go | `go build -gcflags=-S` (`-N -l` at `-O0`) | a single file, the standard library only; Go's own (Plan 9) syntax |

### C / C++: which compiler runs, and `compile_commands.json`

The pane compiles as soon as a file is shown, and a project folder can come from anywhere
(a cloned repository), so a project never chooses the program that runs:

- **The compiler** is `asm_view.cc` (C) / `asm_view.cxx` (C++) from your **user settings**
  when set. Otherwise the compiler the `compile_commands.json` entry names is used only when
  its file name is a known compiler — `gcc`, `g++`, `cc`, `c++`, `clang`, `clang++`, with an
  optional target prefix (`arm-none-eabi-`, `xtensa-esp32-elf-`) and version
  (`gcc-13`, `clang++-17`) — **and** that name on your PATH is the very same file. Anything
  else (`./build.sh`, a compiler inside the repository, one not on PATH) is not run:
  `clang` / `gcc` / `cc` from PATH is used instead, and a failed compile says so.
- **`compile_commands.json` contributes flags only**, from an allow-list: include paths
  (`-I`, `-isystem`, `-iquote`, `-idirafter`, `-isysroot`, `--sysroot`), defines (`-D`,
  `-U`), the standard (`-std=`), the target (`-target`, `--target=`), a fixed list of
  target flags and a set of `-f…` that change code generation (`-fno-exceptions`,
  `-fPIC`, `-fvisibility=…` …). The target flags: `-m16` / `-m32` / `-m64` / `-mx32`;
  `-march=`, `-mcpu=`, `-mtune=`, `-mabi=`, `-mfpu=`, `-mfloat-abi=`, `-mcmodel=` and a
  few more `-m<name>=<value>`; on / off switches for x86 features (`-msse4.2`, `-mavx2`,
  `-mavx512f`, `-mfma`, `-mbmi2`, `-mpopcnt` …), ARM (`-mthumb`, `-marm`,
  `-munaligned-access` …), RISC-V (`-mrelax`, `-msave-restore` …) and Xtensa as ESP-IDF
  uses it (`-mlongcalls`, `-mtext-section-literals` …), each also as `-mno-<name>`.
  Everything else is dropped — among others plugins (`-fplugin=`, `-Xclang -load`),
  `-mllvm …`, `-B`, `-specs=`, `-wrapper`, response files (`@file`), `-Xpreprocessor` /
  `-Xassembler` (with their argument), and flags that write files (`-save-temps`,
  `-fdump-*`, `-o`, `-MF`).
- **Only in a trusted folder.** The database is used only when the editor trusts the file's
  folder (*Project: Trust This Folder*, Untitled 3000 0.6.0 and later); in an untrusted
  folder, or on an editor without folder trust, only your own `asm_view.cflags` apply and
  the pane says so. The search for the file stops at the project folder (without a project:
  the file's own folder and its `build/`).
- A value after `-D` / `-U` / `-target` or a path starting with `@` is dropped (GCC and clang
  would read it as a response file), the `-ftemplate-depth=` / `-fconstexpr-depth=` /
  `-fconstexpr-steps=` flags are not passed on, and a compile whose arguments still hold
  one starting with `@` is refused.
- The database is read again only when it changes, and one over 16 MB is not read.
- The C / C++ compiler is capped at 4 GB of memory (a Job Object on Windows, `RLIMIT_AS` on
  Linux; not on macOS, where only the 60 s timeout bounds it).
- **Cross compilers** (ESP-IDF's `xtensa-esp32-elf-gcc`, `arm-none-eabi-gcc`): put the
  toolchain on PATH (ESP-IDF's `export` script does) and the database's compiler is used,
  or name it in your user settings:

  ```json
  { "asm_view.cc": "/opt/esp/tools/xtensa-esp-elf/bin/xtensa-esp32-elf-gcc" }
  ```

  Either way the target's flags come from the database, and the pane shows the target's
  assembly.
- `asm_view.cc`, `cxx`, `cflags`, `rustc` and `go` are read from your user settings only:
  the same settings in a project's `.untitled/project.json` are ignored (the status bar
  says so once). They are also marked `"scope": "machine"`, which Untitled 3000 0.6.0 and
  later hold back from an untrusted folder's `project.json` by themselves.
- Programs are found as full paths, in the absolute folders of PATH only — never in the
  current folder or the file's folder (on Windows a bare program name would be looked up
  there first). A setting with a folder in it must be a full path. On Windows only `.exe`
  / `.com` programs run (a `.bat` / `.cmd` would go through `cmd.exe`).

### Compiling

- One compile runs per tab: typing on starts a new one and stops the old one (its
  processes are killed), as does closing the tab or stopping the plugin. A compile has
  60 s. On Windows the process tree is stopped with
  `%SYSTEMROOT%\System32\taskkill.exe` (`C:\Windows` when `SYSTEMROOT` is not set).
- C / C++ compile in the file's folder (stdin), Rust and Go in a temporary folder that is
  removed afterwards; Go runs with `GOWORK=off`.
- At most 8 MB of the compiler's output is read; a longer listing is cut there (the pane's
  label says so) and the compiler is stopped.
- Go builds are heavier, so a Go tab compiles 1.5 s later after typing than other tabs
  (saving the file, or changing the level, compiles at once); cgo is off
  (`CGO_ENABLED=0`), so a file with `import "C"` does not build.

Errors: C and C++ files have clangd for them, so they only appear in the pane; for Rust and
Go files they are also diagnostics (squiggles, Problems pane).

![A Go file and its listing in Go's own syntax (go build -gcflags=-S on arm64): sumSquares is inlined into main, so line 7 lights up in both](docs/images/go.png)

## Commands

| Command | What it does |
|---|---|
| **Assembly: Show Side by Side** (`asm_view.show`) | Show the assembly of the current tab next to it |

## Settings

| Setting | Default | What it does |
|---|---|---|
| `asm_view.default_opt` | `"-O2"` | The optimisation level a tab starts with |
| `asm_view.intel_syntax` | `true` | x86: Intel syntax instead of AT&T |
| `asm_view.cc` | `""` | The C compiler, user settings only (empty: compile_commands.json's when it passes the check above, else clang, gcc, cc) |
| `asm_view.cxx` | `""` | The C++ compiler, user settings only (empty: as for `cc`, else clang++, g++, c++) |
| `asm_view.cflags` | `[]` | More C / C++ flags, user settings only, e.g. `["-std=c++20", "-march=native"]` |
| `asm_view.use_compile_commands` | `true` | Take the flags of the nearest `compile_commands.json` (its folder, the folders above up to the project, and their `build/`), in a trusted folder only |
| `asm_view.rustc` | `"rustc"` | The Rust compiler, user settings only |
| `asm_view.rust_edition` | `"2021"` | The Rust edition |
| `asm_view.go` | `"go"` | The Go tool, user settings only |
| `asm_view.demangle` | `true` | Demangle C++ / Rust names with c++filt / rustfilt |

## How it works

`toolchains.py` builds the command and parses the output (pure functions, tested on
captured gcc, clang and Go listings) and checks the `compile_commands.json` entry;
`runner.py` runs it in a temporary folder, reading its output up to the cap, and stops it
when a newer compile of the tab starts;
`main.py` is a preview provider (`ctx.preview_provider`) whose session compiles on
`text_changed` / `saved` / `shown` and follows `caret_moved`. Only `untitled3000.api` and
the standard library are imported.

## Tests

`tests/asm_view/`: the commands and parsers, the runner with a stand-in compiler (and the
real clang / gcc when installed), the preview sessions on a fake editor, the install
checks. `uv run pytest tests/asm_view`.
