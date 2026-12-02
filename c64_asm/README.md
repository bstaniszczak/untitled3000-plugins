# C64 Studio (`c64_asm`)

![C64 Studio: 6502 source with colours and the cycles of each instruction in the gutter, the selected raster loop's cycle sum in the status bar, the build message on the left](docs/images/overview.png)

6502 assembly for the **Commodore 64** in Untitled 3000: colours, cycle counts, hovers that
know the C64's memory map, completion, build-and-run with **ACME**, **64tass** or
**KickAssembler**, **debugging in the VICE emulator** (breakpoints, stepping, registers,
memory, disassembly), a **sprite editor** and **.d64 disk images**.

Needs Untitled 3000 **0.5.0** or later (plugin API 1.3).

## Getting set up

Install an assembler and VICE:

- [ACME](https://sourceforge.net/projects/acme-crossass/) (`acme`), or
  [64tass](https://sourceforge.net/projects/tass64/) (`64tass`), or
  [KickAssembler](http://theweb.dk/KickAssembler/) (a jar; set `c64_asm.kickass_jar`, needs
  Java);
- [VICE](https://vice-emu.sourceforge.io/) (`x64sc`).

- macOS (Homebrew): `brew install acme tass64 vice`; Linux: the distribution's `acme`,
  `64tass` and `vice` packages; Windows: the projects' downloads (VICE's GTK3 build), then
  add their folders to PATH or name the programs in the settings.

Put them on PATH or name them in the settings below. A bare name is looked up only in the
absolute folders of PATH (never the current or the source's folder); a name with a folder
must be a full path. On Windows only `.exe` / `.com` programs run (not `.bat` / `.cmd`, which
go through `cmd.exe`). `c64_asm.kickass_jar` must be a full path too. Files ending in `.asm`, `.a`, `.a65`,
`.s65`, `.tas`, `.inc`, `.6502` or `.65s` get the features. Debugging needs ACME or 64tass
(KickAssembler programs build and run, but do not debug).

**First steps**: open a folder with a `.asm` file (the example below), press **Ctrl+F5** to
build it and run it in VICE, then **F9** on a line and **F5** to stop there in the debugger.

| Key (in an assembly file / while debugging) | Command |
|---|---|
| Ctrl+Shift+B | C64: Build PRG |
| Ctrl+F5 | C64: Build and Run in VICE |
| F5 | C64: Debug in VICE (Continue when stopped) |
| F9 | C64: Toggle Breakpoint |
| F6 / F10 / F11 / Shift+F11 | Pause / Step Over / Step Into / Step Out |
| Shift+F5 | C64: Stop Debugging |

## Using it

A typical session, with the small program of the screenshots (`main.asm`, ACME syntax: a
greeting printed with the KERNAL and raster bars in the border).

1. **Open or create a source file.** Open the folder with your program and its `.asm`
   file, or create a new file and save it as `main.asm` (any of the endings above works).
   The code gets colours, and the gutter shows the cycles of each instruction next to the
   line numbers (`4+`: one more when a page is crossed, `2+`: a branch). Select a few lines
   (the raster loop in the first screenshot) and the status bar sums them up:
   `Σ 24-29 cycles · 19 bytes`. Hover an instruction for its addressing modes and opcodes,
   or a number such as `$d020` for what lives there; completion offers instructions,
   directives and the file's labels. **C64: Toggle Cycle Counts** hides the cycles.
2. **Build.** **Ctrl+Shift+B** (**C64: Build PRG**) saves the file if it changed and
   assembles it into `build/main.prg` (with the VICE labels `main.vs` and the listing
   `main.lst`; the folder is `c64_asm.output_dir`). The status bar says
   `C64: main.prg built (115 bytes, acme)`, bottom left in the first screenshot. Errors and
   warnings become squiggles: F8 goes to the next one, the Problems pane lists them.
3. **Run in VICE.** **Ctrl+F5** (**C64: Build and Run in VICE**) builds and starts `x64sc`
   with the program autostarted, at normal speed, its labels loaded into VICE's monitor
   (`ALT+H` in VICE opens it):

   ![The example program running in VICE: the text printed by the KERNAL and raster bars in the border](docs/images/vice.png)

   Change the code and press Ctrl+F5 again: the VICE started before is closed first
   (`c64_asm.restart_vice`).
4. **Set a breakpoint and debug.** Put the caret on a line with an instruction and press
   **F9** (**C64: Toggle Breakpoint**): the line gets a red mark. **F5** (**C64: Debug in
   VICE**) builds the file, starts VICE under the debugger, opens the **C64 Debug** pane at
   the bottom and autostarts the program. When it reaches the breakpoint, the line lights
   up in yellow and the pane shows the machine's state:

   ![A debug session stopped on a breakpoint at line 28: the C64 Debug pane with the registers, flags, the disassembly from PC with source lines and the screen memory](docs/images/debug.png)

   On the left: the registers, the NV-BDIZC flags (the ones that changed are highlighted)
   and the disassembly from PC with the source line of each instruction. On the right: a
   memory window; type an address (`$0400` or decimal) or pick zero page, stack, screen,
   VIC-II, SID, colour RAM or CIA from the list. Then **F10** steps over (a JSR runs to its
   return), **F11** steps into, **Shift+F11** steps out to the RTS, **F5** continues to the
   next breakpoint, **F6** pauses a running program and **Shift+F5** stops and closes VICE;
   the pane's buttons (Continue, Pause, Over, Into, Out, Stop) do the same. F9 works while
   the program runs too. **C64: Toggle Debug Pane** shows or hides the pane. Debugging needs
   ACME or 64tass: their listing maps lines to addresses.
5. **Draw a sprite.** Select the 21 `!byte` / `.byte` lines of a sprite (63 bytes) and run
   **C64: Sprite Editor** from the command palette (without a selection, draw a new one).
   The **C64 Sprite** pane opens on the right:

   ![The sprite editor with a ship: the 24 x 21 grid, the colours, the tools and the preview](docs/images/sprite.png)

   Click or drag on the grid to paint, right-click to erase. **Hires** or **Multicolor**
   (then pick the pen: the sprite colour or $D025 / $D026), the background and sprite
   colours from the C64 palette, **Clear**, **Invert**, flip and shift by a pixel; the
   preview below shows the sprite at twice its size. **From selection** reads the selected
   lines again; **Into code** writes the sprite back into the file, 21 lines of three bytes
   in binary, so the shape shows in the source: it replaces the selection, or goes above
   the caret's line when nothing is selected.
6. **Make a disk image.** **C64: Build Disk Image (.d64)** (command palette) builds the
   program and writes `build/main.d64` with it on (VICE's `c1541`); the status bar gives
   the line to load it, `LOAD"main",8,1`. Attach the image in VICE (or start
   `x64sc build/main.d64`) to load it the way a real C64 would.

## Versions and platforms

- **VICE 3.5 or newer** for debugging: the debugger talks to VICE's binary monitor
  (`-binarymonitor`), which VICE has since 3.5.
- Tested with **ACME 0.97**, **64tass 1.60.3243** and **VICE 3.10** (`x64sc`, `c1541`).
  KickAssembler's command line and messages are covered by unit tests only (no real
  KickAssembler run).
- Tested on **macOS** only so far. Windows and Linux are untested: the plugin uses nothing
  platform-specific, but reports are welcome.
- Windows: the official VICE zip (the GTK3 build, e.g. `GTKVICE-3.10-win64.zip`) has the
  programs in its `bin\` folder — `GTKVICE-3.10-win64\bin\x64sc.exe` and
  `GTKVICE-3.10-win64\bin\c1541.exe`. Add that folder to PATH, or set `c64_asm.vice` and
  `c64_asm.c1541` to the full paths.

## Programs come from your user settings

The settings that name a program or its arguments — `c64_asm.acme`, `c64_asm.tass`,
`c64_asm.java`, `c64_asm.kickass_jar`, `c64_asm.vice`, `c64_asm.c1541`,
`c64_asm.extra_args` and `c64_asm.vice_args` — are read from your user settings (and the
defaults) only. A project's `.untitled/project.json` comes with a cloned repository, so its
values for them are ignored (the status bar says so once). They are also marked
`"scope": "machine"`, so Untitled 3000 0.6.0 and later hold them back from an untrusted
folder's `project.json` as well. The other settings work per project as usual.

**Where builds write.** `c64_asm.output_dir` may differ per project, but a project's value
must be a folder inside the source's folder: an absolute path, a drive (`C:`), or `..` or a
symbolic link leading out of it is ignored (the status bar says so once) and the build goes
to your own value or `build`. Only your user settings may name a folder elsewhere
(`"c64_asm.output_dir": "/home/me/c64-builds"`). A `.prg`, `.vs`, `.lst` or `.d64` there
that is a symbolic link is not written through: the build stops and names it.

Building code you did not write is running code you did not write: **KickAssembler** can
load Java plugins named in the sources (`.plugin`), which run with your rights, and every
assembler reads whatever files the source includes. With Untitled 3000 0.6.0 or later,
KickAssembler builds only in a folder you trusted (*Project: Trust This Folder*); elsewhere
the build stops with a message saying so. ACME and 64tass have no plugins and build
anywhere. Older editors have no trusted folders, so there KickAssembler builds wherever you
ask: build untrusted sources the way you would run untrusted programs.

## What it does

- **Colours** for instructions, labels, numbers, directives (`!byte`, `.text`, `*=`,
  `BasicUpstart2`), strings and comments (`;`, and `//` for KickAssembler). The editor has
  no 6502 syntax, so these are the plugin's highlights. They and the cycle counts follow
  typing a moment after the last change; files over 400 K characters (big generated data
  includes) get neither.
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
  `build/<name>.prg` and VICE labels next to the file (`c64_asm.output_dir`); errors and
  warnings become diagnostics (squiggles, F8, Problems pane).
  The assembler is `c64_asm.assembler`, or picked from the file: `!to` / `!byte` → ACME,
  `BasicUpstart2` / `.pc =` / `//` comments → KickAssembler, `.cpu` / `.enc` → 64tass, else
  the first one installed.
- **C64: Build and Run in VICE** (Ctrl+F5 in an assembly file): builds, then starts `x64sc`
  with the `.prg` autostarted (injected into RAM) and the labels loaded into its monitor
  (`ALT+H` / `ALT+M` in VICE). Running again closes the VICE started before.
- **Debugging** (**C64: Debug in VICE**, F5 in an assembly file):
  - F9 sets a breakpoint on the caret's line (a red mark); breakpoints set while the program
    runs reach VICE at once.
  - The file is built, VICE starts with its binary monitor (on a free local port) and the labels, the breakpoints
    are set on the addresses of their lines (from the assembler's listing — ACME or 64tass;
    lines without code are reported), then the program autostarts.
  - When it stops, the line lights up (yellow), the **C64 Debug** pane (bottom) shows the
    registers and the NV-BDIZC flags (changed ones highlighted), the disassembly from PC
    with source lines, and a memory window (an address, or zero page / stack / screen /
    VIC-II / SID / color RAM / CIA).
  - Keys while debugging: **F5** continue, **F6** pause, **F10** step over (a JSR runs to its
    return), **F11** step into, **Shift+F11** step out (to the RTS), **Shift+F5** stop (closes
    VICE). The pane has the same buttons. They only apply in assembly files / while a C64
    session runs; elsewhere F5 … stay the editor's debugger keys.
- **Sprite editor** (**C64: Sprite Editor**): a 24 × 21 grid, hires or multicolor (12 × 21
  double-wide pixels with the $D025 / sprite / $D026 colours), the C64 palette, clear /
  invert / flip / shift and a preview. Select the `!byte` / `.byte` lines of a sprite (63
  bytes) to edit it; **Into code** writes it back — one row per line, in binary, so the shape
  shows in the source (`!byte` for ACME, `.byte` for 64tass / KickAssembler).
- **Disk images** (**C64: Build Disk Image (.d64)**): builds the `.prg` and writes
  `<name>.d64` next to the `.prg` with the program on it (VICE's `c1541`); `LOAD"<name>",8,1`. The
  example's disk, as `c1541 -attach build/main.d64 -list` shows it:

  ```
  0 "main            " 01 2a
  1    "main"             prg
  663 blocks free.
  ```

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
| **C64: Debug in VICE** (`c64_asm.debug`) | F5: build and debug (continue when stopped) |
| **C64: Toggle Breakpoint** (`c64_asm.toggle_breakpoint`) | F9: a breakpoint on the caret's line |
| **C64: Pause** (`c64_asm.pause`) | F6 |
| **C64: Step Over** (`c64_asm.step_over`) | F10 |
| **C64: Step Into** (`c64_asm.step_into`) | F11 |
| **C64: Step Out** (`c64_asm.step_out`) | Shift+F11 |
| **C64: Stop Debugging** (`c64_asm.stop_debug`) | Shift+F5: stop and close VICE |
| **C64: Toggle Debug Pane** (`c64_asm.toggle_debug_pane`) | Show or hide the C64 Debug pane |
| **C64: Sprite Editor** (`c64_asm.sprite_editor`) | Edit the selected sprite, or draw a new one |
| **C64: Build Disk Image (.d64)** (`c64_asm.build_disk`) | The program on a `.d64` |

## Settings

| Setting | Default | What it does |
|---|---|---|
| `c64_asm.assembler` | `"auto"` | `acme`, `64tass`, `kickass` or `auto` (from the file's syntax) |
| `c64_asm.acme` | `"acme"` | The ACME program (user settings only, like the other program settings) |
| `c64_asm.tass` | `"64tass"` | The 64tass program |
| `c64_asm.kickass_jar` | `""` | KickAss.jar |
| `c64_asm.java` | `"java"` | Java for KickAssembler |
| `c64_asm.output_dir` | `"build"` | Where the `.prg`, labels, listing and `.d64` go, relative to the file's folder; a project's value must stay inside that folder, only your user settings may name another one |
| `c64_asm.extra_args` | `[]` | More assembler arguments, e.g. `["-DDEBUG=1"]` |
| `c64_asm.vice` | `"x64sc"` | The emulator |
| `c64_asm.vice_args` | `[]` | More VICE arguments. VICE runs at 100 % speed (the plugin passes `+warp +autostart-warp`); `["-warp"]` turns warp mode on, `["-autostart-warp"]` only for the load |
| `c64_asm.restart_vice` | `true` | Close the VICE started before when running again |
| `c64_asm.monitor_port` | `0` | The port of VICE's binary monitor while debugging (127.0.0.1); `0` picks a free port at each start, a port in use is reported (no attaching to another VICE) |
| `c64_asm.c1541` | `"c1541"` | VICE's disk tool (for `.d64` images) |
| `c64_asm.colors` | `true` | Colour the code |
| `c64_asm.show_cycles` | `true` | Cycles in the gutter |

## Not yet

Debugging KickAssembler programs (no listing of addresses per line: Run works), memory
writes and register edits from the pane, watchpoints, a character set editor, macro
expansion and the undocumented opcodes. Cycle counts are per instruction; loops are summed
by selecting them. The editor's own Debug panes are for its debug adapters, which plugins
cannot add, so the C64 debugger has its own pane and keys.

## How it works

`opcodes.py` holds the 151 documented opcodes (modes, sizes, cycles, page-crossing
penalties, flags), `c64map.py` the memory map, `parse.py` reads lines (labels,
instructions and modes, directives, constants, comments) without assembling, and
`assemblers.py` builds the command lines and reads the messages, `listing.py` maps source
lines to addresses, `disasm.py` disassembles, `sprite.py` reads and writes sprites and the
`c1541` command. The debugger backend (`dbg_backend/`, `env: "plugin"`, standard library
only) talks to VICE's binary monitor (`vicemon.py`) and sends the stops as notifications;
`debugger.py` is the editor side. The editor side uses
highlights, margin markers, a status field, hover and completion providers and
diagnostics. Only `untitled3000.api` and the standard library are imported.

## Tests

`tests/c64_asm/`: the opcode table and memory map, the line reader, the assemblers' command
lines and messages, the glue on a fake editor (with a stand-in assembler and VICE), the
install checks. `uv run pytest tests/c64_asm`.
