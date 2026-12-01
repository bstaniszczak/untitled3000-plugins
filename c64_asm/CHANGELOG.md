# Changelog — C64 Studio (`c64_asm`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `c64_asm/vX.Y.Z`.

## [Unreleased]

The first version. Needs Untitled 3000 0.5.0 (plugin API 1.3).

### Added

- 6502 assembly files (`*.asm`, `*.a`, `*.a65`, `*.s65`, `*.tas`, `*.inc`, `*.6502`,
  `*.65s`) in the syntax of ACME, 64tass and KickAssembler: **colours** for instructions,
  labels, numbers, directives, strings and comments.
- **Cycles** of every instruction in the gutter (`4`, `4+` when crossing a page adds one,
  `2+` for branches; the tooltip has the mode, the range and the size) and the sum for the
  selection in the status bar (`Σ 13-16 cycles · 9 bytes`). Zero page vs absolute follows
  the constants the file defines.
- **Hover**: an instruction's modes with opcodes, sizes and cycles (the line's mode in
  bold) and the flags it changes; a number or constant in hex, decimal and binary with what
  lives there on a C64 (VIC-II, SID, CIA registers, KERNAL routines, vectors, screen and
  colour RAM) and the colour name for 0–15; a label's line.
- **Completion**: instructions, the assembler's directives (after `!` or `.` too), the
  file's labels and constants.
- **C64: Build PRG** (Ctrl+Shift+B in an assembly file; a changed file is saved first) with
  ACME, 64tass or KickAssembler — chosen by `c64_asm.assembler` or the file's syntax — into
  `build/<name>.prg` with VICE labels; errors and warnings as diagnostics.
- **Debugging in VICE** (**C64: Debug in VICE**, F5): breakpoints on lines (F9, marked red,
  set on the addresses of the ACME / 64tass listing), the program autostarted under VICE's
  binary monitor (a backend), the stopped line in yellow, F5 / F6 / F10 / F11 / Shift+F11 /
  Shift+F5 for continue / pause / step over / into / out / stop (only in assembly files and
  while a session runs), and the **C64 Debug** pane: registers and flags, the disassembly
  from PC with source lines, a memory window.
- **Sprite editor** (**C64: Sprite Editor**): hires and multicolor, the C64 palette, clear /
  invert / flip / shift, a preview; reads the selected `!byte` / `.byte` lines and writes
  the sprite back one row per line in binary.
- **C64: Build Disk Image (.d64)** with VICE's `c1541`.
- **C64: Build and Run in VICE** (Ctrl+F5 in an assembly file): `x64sc` autostarts the
  `.prg` with the labels in its monitor, at 100 % speed (`+warp +autostart-warp`: VICE
  otherwise boots and loads in warp mode); the VICE started before is closed first.
