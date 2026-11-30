# Changelog — Vim (`vim`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `vim/vX.Y.Z`.

## [0.2.0] - 2026-11-30

### Changed

- The plugin uses the editor's **plugin API 1.1** instead of `host/shim.py` (removed): context keys,
  status fields, caret styles, undo groups, scrolling and typed text. It needs Untitled 3000
  **0.3.0** or later.
- Disabling or removing the plugin now restores the editor: block caret, status fields and the
  swallowed typing.
- `zb` puts the *last* display row of a wrapped line on the last row of the view. `Ctrl-D`,
  `Ctrl-U`, `Ctrl-F` and `Ctrl-B` count display rows, so they work across wrapped lines and folds.

### Removed

- The setting `vim.debug_keys` (raw key events of the editor widgets). **Vim: Show Key Log**
  and **Vim: Diagnose** remain.
- The macOS Control key guard: since editor 0.2.3 the physical Control key is `super`.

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
