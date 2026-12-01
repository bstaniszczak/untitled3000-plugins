# C64 Studio (`c64_asm`)

6502 assembly for the **Commodore 64** in Untitled 3000: colours, cycle counts, hovers that
know the C64's memory map, completion, and build-and-run with **ACME**, **64tass** or
**KickAssembler** and the **VICE** emulator.

Needs Untitled 3000 **0.5.0** or later (plugin API 1.3).

## Getting set up

Install an assembler and VICE:

- [ACME](https://sourceforge.net/projects/acme-crossass/) (`acme`), or
  [64tass](https://sourceforge.net/projects/tass64/) (`64tass`), or
  [KickAssembler](http://theweb.dk/KickAssembler/) (a jar; set `c64_asm.kickass_jar`, needs
  Java);
- [VICE](https://vice-emu.sourceforge.io/) (`x64sc`).

Put them on PATH or name them in the settings below. Files ending in `.asm`, `.a`, `.a65`,
`.s65`, `.tas`, `.inc`, `.6502` or `.65s` get the features.

## What it does

- **Colours** for instructions, labels, numbers, directives (`!byte`, `.text`, `*=`,
  `BasicUpstart2`), strings and comments (`;`, and `//` for KickAssembler). The editor has
  no 6502 syntax, so these are the plugin's highlights.
- **Cycles in the gutter**: `4`, `4+` when an indexed read crossing a page takes one more,
  `2+` for branches (3 taken, 4 taken to another page). The tooltip gives the addressing
  mode, the range and the size. Select lines to see their sum in the status bar:
  `Σ 13-16 cycles · 9 bytes` — handy for raster timing. Zero page or absolute follows the
  value of the constants the file defines (`zp = $fb`); labels of code count as absolute.
- **Hover**:
  - on an instruction: every addressing mode with its opcode, size and cycles (the line's
    mode in bold) and the flags it changes;
  - on a number or constant: hex, decimal and binary, what lives there on a C64 (`$D020`
    the border colour, `$D012` the raster line, `$FFD2` KERNAL CHROUT, `$0314` the IRQ
    vector, screen and colour RAM, SID and CIA registers) and the colour's name for 0–15;
  - on a label: its line.
- **Completion**: instructions, the assembler's directives (also right after `!` or `.`),
  the file's labels and constants.
- **C64: Build PRG** (Ctrl+Shift+B in an assembly file): saves the file if it changed, then
  `build/<name>.prg` and VICE labels next to the file; errors and warnings become diagnostics (squiggles, F8, Problems pane).
  The assembler is `c64_asm.assembler`, or picked from the file: `!to` / `!byte` → ACME,
  `BasicUpstart2` / `.pc =` / `//` comments → KickAssembler, `.cpu` / `.enc` → 64tass, else
  the first one installed.
- **C64: Build and Run in VICE** (Ctrl+F5 in an assembly file): builds, then starts `x64sc`
  with the `.prg` autostarted (injected into RAM) and the labels loaded into its monitor
  (`ALT+H` / `ALT+M` in VICE). Running again closes the VICE started before.

A small ACME example:

```asm
!to "border.prg", cbm
*= $0801
!byte $0c,$08,$0a,$00,$9e,$32,$30,$36,$31,$00,$00,$00   ; 10 SYS 2061

BORDER = $d020
start   inc BORDER
        jmp start
```

## Commands

| Command | What it does |
|---|---|
| **C64: Build PRG** (`c64_asm.build`) | Assemble the current file into a `.prg` |
| **C64: Build and Run in VICE** (`c64_asm.run`) | Assemble and run it in VICE |
| **C64: Toggle Cycle Counts** (`c64_asm.toggle_cycles`) | Show or hide the cycles in the gutter |

## Settings

| Setting | Default | What it does |
|---|---|---|
| `c64_asm.assembler` | `"auto"` | `acme`, `64tass`, `kickass` or `auto` (from the file's syntax) |
| `c64_asm.acme` | `"acme"` | The ACME program |
| `c64_asm.tass` | `"64tass"` | The 64tass program |
| `c64_asm.kickass_jar` | `""` | KickAss.jar |
| `c64_asm.java` | `"java"` | Java for KickAssembler |
| `c64_asm.output_dir` | `"build"` | Where the `.prg` and labels go (relative to the file's folder) |
| `c64_asm.extra_args` | `[]` | More assembler arguments, e.g. `["-DDEBUG=1"]` |
| `c64_asm.vice` | `"x64sc"` | The emulator |
| `c64_asm.vice_args` | `[]` | More VICE arguments, e.g. `["-warp"]` |
| `c64_asm.restart_vice` | `true` | Close the VICE started before when running again |
| `c64_asm.colors` | `true` | Colour the code |
| `c64_asm.show_cycles` | `true` | Cycles in the gutter |

## Not yet

Debugging through VICE's remote monitor (breakpoints from the gutter, registers, stepping,
memory), a sprite / character editor, `.d64` disk images, macro expansion and the
undocumented opcodes. Cycle counts are per instruction; loops are summed by selecting them.

## How it works

`opcodes.py` holds the 151 documented opcodes (modes, sizes, cycles, page-crossing
penalties, flags), `c64map.py` the memory map, `parse.py` reads lines (labels,
instructions and modes, directives, constants, comments) without assembling, and
`assemblers.py` builds the command lines and reads the messages. The editor side uses
highlights, margin markers, a status field, hover and completion providers and
diagnostics. Only `untitled3000.api` and the standard library are imported.

## Tests

`tests/c64_asm/`: the opcode table and memory map, the line reader, the assemblers' command
lines and messages, the glue on a fake editor (with a stand-in assembler and VICE), the
install checks. `uv run pytest tests/c64_asm`.
