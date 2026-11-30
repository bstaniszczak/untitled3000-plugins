# Changelog — Vim (`vim`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `vim/vX.Y.Z`.

## [0.1.0] - 2026-11-30

### Added

- **Modes**: normal, insert, replace (`R`, the editor's overtype), visual, visual line and
  visual block (`Ctrl-V` / `Ctrl-Q`). A block caret outside insert mode, and the mode,
  pending keys and macro recording in a status bar field of the plugin's own.
- **Motions, operators, text objects** with counts, following Vim's rules. This covers `cw`
  as `ce`, exclusive to linewise, and `gq` / `gw` reflow to `textwidth` keeping the
  comment leader.
- **Registers** `" 0 1-9 - a-z A-Z _` (blockwise from visual block), and `.` repeat. The
  repeat includes the text an insert typed.
- **Visual block**: `d x y c s r ~ u U > < J I A $A D C`, `o` / `O`. `I`, `A` and `c` type
  on every line of the block.
- **Search** `/ ? n N * # g* g#`:
  - It works as a motion for operators.
  - It accepts Vim patterns (translated to Python `re`) and follows smartcase and
    wrapscan.
  - Matches are highlighted, the current one also while typing, and patterns have a
    history.
- **Command line** `:` with editing, history, Tab completion and ranges with marks and
  patterns. The Ex commands for files, tabs, editing (`:s :g :v :norm :sort` …), registers,
  marks, jumps, changes and options work, and any editor command runs by id.
- **Marks** `a-z`, `A-Z` (across files) and the special marks. They move with edits.
- The **jumplist** (`Ctrl-O` / `Ctrl-I`) works across tabs and files, and the **changelist**
  (`g;` / `g,`).
- **Macros** `q` / `@` / `@@` / `@:` record the text typed in insert mode and stop at a
  failing motion.
- **Ctrl keys**: on Windows and Linux, the editor keeps its common Ctrl shortcuts by default
  (`handle_keys`). On macOS, Vim's Ctrl is the physical Control key.
- Commands **Vim: Toggle Emulation**, **Vim: Show Key Log**, **Vim: Diagnose**.
