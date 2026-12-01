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
| C / C++ | the compiler of the nearest `compile_commands.json` entry for the file, else `clang` / `gcc` / `cc` (`clang++` / `g++` / `c++`) | the entry's include paths, defines, standard and target are used — a cross compiler (ESP-IDF's `xtensa-esp32-elf-gcc`, `arm-none-eabi-gcc`) shows its target's assembly. The source goes in on stdin with the file's folder on the include path |
| Rust | `rustc --crate-type lib --emit asm` | a single file, no Cargo dependencies; code that is neither `pub` nor used is optimised away |
| Go | `go build -gcflags=-S` (`-N -l` at `-O0`) | a single file, the standard library only; Go's own (Plan 9) syntax |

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
| `asm_view.cc` | `""` | The C compiler (empty: compile_commands.json's, else clang, gcc, cc) |
| `asm_view.cxx` | `""` | The C++ compiler (empty: compile_commands.json's, else clang++, g++, c++) |
| `asm_view.cflags` | `[]` | More C / C++ flags, e.g. `["-std=c++20", "-march=native"]` |
| `asm_view.use_compile_commands` | `true` | Use the nearest `compile_commands.json` (its folder, the folders above up to the project, and their `build/`) |
| `asm_view.rustc` | `"rustc"` | The Rust compiler |
| `asm_view.rust_edition` | `"2021"` | The Rust edition |
| `asm_view.go` | `"go"` | The Go tool |
| `asm_view.demangle` | `true` | Demangle C++ / Rust names with c++filt / rustfilt |

## How it works

`toolchains.py` builds the command and parses the output (pure functions, tested on
captured gcc, clang and Go listings); `runner.py` runs it in a temporary folder;
`main.py` is a preview provider (`ctx.preview_provider`) whose session compiles on
`text_changed` / `saved` / `shown` and follows `caret_moved`. Only `untitled3000.api` and
the standard library are imported.

## Tests

`tests/asm_view/`: the commands and parsers, the runner with a stand-in compiler (and the
real clang / gcc when installed), the preview sessions on a fake editor, the install
checks. `uv run pytest tests/asm_view`.
