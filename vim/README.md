# Vim (`vim`)

Vim emulation for Untitled 3000: modes, motions, operators, text objects, registers, visual
modes (characterwise, linewise, block), search, the `:` command line with Ex commands,
marks, jumps and macros. Typing in insert mode stays the editor's own, so completion,
auto-indent, brackets and multi-caret keep working.

Needs Untitled 3000 **0.3.0** or later (plugin API 1.1).

## What works

- **Modes**: normal, insert, replace (`R`), visual (`v`), visual line (`V`), visual block
  (`Ctrl-V`; also `Ctrl-Q`). A block caret outside insert mode. The mode and the keys
  typed so far are shown in a status bar field of the plugin's own (`NORMAL  2d`,
  `-- VISUAL BLOCK --`, `recording @a`).
- **Motions** (with counts): `h j k l 0 ^ $ g_ | w W b B e E ge gE gg G f F t T ; , % { }
  H M L + - _`, arrows, Home / End, `'x` and `` `x `` (marks).
- **Operators**: `d c y > < = g~ gu gU g? gq gw` with any motion or text object. Doubling
  works on lines (`dd 3>> gUU gqq`). `cw` acts as `ce`, and the exclusive-to-linewise rules
  follow Vim.
- **Text objects**: `iw aw iW aW i( a( ib i{ a{ iB i[ a[ i< a< i" a" i' a' i` a` ip ap is as`.
- **Actions**: `x X D C s S Y p P gp gP J gJ r R ~ i a I A gi gI o O u Ctrl-R Ctrl-A
  Ctrl-X ZZ ZQ gv`, and `.` (with a new count; it also repeats the text an insert typed).
- **Registers**: `"`, `0`, `1`–`9`, `-`, `a`–`z` (`A`–`Z` append), `_`; blockwise registers
  from visual block.
- **Visual**:
  - In visual and visual line mode: motions, `o`, and `iw` / `a(` … to extend. Commands on
    the selection: `d x y c s > < ~ u U J r p I A gq`.
  - In visual block mode: `d x y c s r ~ u U > < J I A $A D C`, with `o` / `O` for the
    corners.
  - `I`, `A` and `c` type on the first line and repeat the text on the other lines at
    `<Esc>`. `A` pads short lines with spaces, `I` skips lines that do not reach the block.
- **Scrolling**: `zt zz zb`, `Ctrl-E Y D U F B`.
- **Search**: `/ ? n N * # g* g#`, which also work with operators (`d/foo<CR>`).
  - Vim patterns: `\< \> \( \) \| \{n,m} \{-} \v \V \c \C \zs \ze` and classes such as
    `\s \d \w`.
  - Search follows smartcase and wrapscan. Every match is highlighted until `:noh`.
  - While a pattern is typed, its match is highlighted. Up / Down browse the history.
- **Command line** `:` has its own status bar field.
  - Editing: `BS Ctrl-U Ctrl-W`, plus history and Tab completion.
  - Ranges: `% . $ N +N -N 'x '<,'> /pat/ ?pat? ;`.
- **Ex commands**:
  - Files and tabs: `:w :wa :q :wq :x :qa :wqa :e :enew :sav :bn :bp :b N :tabn :tabp`.
  - Editing: `:s (& && ~) :g :v :d :y :pu :m :t :co :> :< :j :sort [n i u !] :norm
    :center :left :right :N`.
  - Information: `:reg :marks :jumps :changes`.
  - Marks: `:delm :k :mark`.
  - Other: `:noh :set`, `:u :red`.
  - Any editor command by its id, e.g. `:lsp.rename`.
- **Options** (`:set`): `ignorecase smartcase wrapscan hlsearch incsearch` (`no…`, `?`,
  `!`), `textwidth` (`:set tw=72`, used by `gq`; the default is 79).
- **Marks**:
  - Kinds: `m{a-z}` marks belong to the buffer. `m{A-Z}` marks remember the file too:
    `'A` shows that tab, or opens the file again when it was closed.
  - Special marks: `'' . ^ [ ] < >`.
  - Marks move with edits, and a mark on a deleted line goes with it.
- **Jumps and changes**:
  - Jumps: `G gg / ? n N * # % { } H M L ' `` ` and `:N`.
  - `Ctrl-O` / `Ctrl-I` (`Tab`) walk the jumps across tabs and files.
  - `g;` / `g,` walk the changes.
- **Macros**:
  - Recording: `q{reg}` … `q`; `q{A-Z}` appends.
  - Running: `@{reg}`, `3@a`, `@@`, `@:`.
  - Text typed in insert or replace mode is recorded. The register holds Vim notation
    (`A;<Esc>j`), so `"ap`, edit, `"ayy` works.
  - A macro stops at a failing motion or search, as in Vim, so recursive macros end.
- One insert session, one normal command, one `:` command and one `@` macro are each one
  undo step.

**Not yet**:
- `:s///c`, `:!` and filters.
- Putting over a visual block (`p` in visual block mode).
- Key mappings and a vimrc.
- `Ctrl-W` window commands.

Marks do not follow edits made outside Vim commands, such as a formatter or the editor's own
commands.

**Status bar on narrow windows.** The editor puts plugin fields after its built-in fields,
which take about 1000 px. Up to editor 0.2.3 the bar does not fit its fields to the window,
so in a window about 1280 px wide (mostly on Windows, where the gaps between fields are
wider) the plugin's mode field can be cut off. The next editor release shrinks the fixed fields
to fit.

## Commands

| Command | What it does |
|---|---|
| **Vim: Toggle Emulation** (`vim.toggle`) | Switch the emulation off / on until restart |
| **Vim: Show Key Log** (`vim.show_key_log`) | The last keys: editor key → Vim key → mode |
| **Vim: Diagnose** (`vim.diagnose`) | A report for bug reports: the plugin's state, modes, undo groups, status fields, Ctrl keys, key log |

## Settings

In the editor's settings, under `"vim": { … }`:

| Setting | Default | What it does |
|---|---|---|
| `vim.enabled` | `true` | The emulation is on (false: loaded, but keys behave as without it) |
| `vim.handle_keys` | `{}` | Which Ctrl keys Vim takes, e.g. `{"ctrl+v": true, "ctrl+r": false}`. See below |
| `vim.ignorecase` | `true` | Searches ignore case |
| `vim.smartcase` | `true` | With `ignorecase`: a pattern with an uppercase letter matches case |
| `vim.wrapscan` | `true` | Searches wrap around the end of the file |
| `vim.hlsearch` | `true` | Highlight every match of the last search until `:noh` |
| `vim.incsearch` | `true` | Highlight the match while typing a pattern |

**Ctrl keys.** On Windows and Linux, Vim takes every Ctrl key except Ctrl+C V X S Z A F P N W
Q K by default. Those keep the editor's shortcuts (copy, paste, save, …). Turn one over to
Vim with `handle_keys`, e.g. `{"ctrl+v": true}` for visual block. On macOS, Vim's Ctrl is the
physical Control key and Command keeps the editor's shortcuts, so Vim takes them all.

## Install

Copy (or symlink) the `vim/` folder into the editor's user plugins folder (**Plugins: Open
Plugins Folder**). Register it in `plugins.json` one level above:
`{ "vim": { "enabled": true } }`. Then restart the editor. After code changes, **Plugins:
Reload Plugin…** is enough. A changed key map needs a restart. The repository README
describes the subfolder install of the next editor version.

## How it works

The plugin API has no raw key hook, so the plugin uses the editor's own key map:
- Every key Vim uses outside insert mode is bound to `vim.feed` with a `when` clause on
  the context key `vim.mode`.
- The key map in `plugin.json` is generated by `tools/vim_keymap.py`, and a test keeps it up
  to date.
- In insert mode, nothing is bound except `Esc` and a few Ctrl keys. Typing is the
  editor's.
- What an insert typed (for `.`, macros and visual block `I` / `A`) is read back from the
  buffer: the text between the insert's start and the caret.

The engine (`engine/`) is pure Python on a small buffer protocol and returns effects: run
a command, scroll, open a file, jump to a mark in another tab. `main.py` glues it to the
API.

**Plugin API 1.1.** The plugin needs nothing but `untitled3000.api`:
- `ctx.set_context` for `vim.on`, `vim.mac`, `vim.ctrl.<letter>` and `vim.mode` (per tab),
- `ctx.status_field` for the mode field and the command line field,
- `view.set_caret` for the block caret and overtype (`R`),
- `view.begin_undo_group` for an insert session as one undo step,
- `ctx.on_text_input` for Option / AltGr letters and dead keys: swallowed in normal mode,
  used by the command line, a search and `f` / `t` / `r`,
- `view.scroll_to_line`, `scroll_lines`, `page_lines`, `shift_line` and `visible_lines` for
  `zt` / `zz` / `zb` and `Ctrl-E` / `Y` / `D` / `U` / `F` / `B`.

The editor restores the caret, context keys, status fields and text handler when the plugin
is disabled or removed.

## Tests

- `tests/vim/`: the engine, on a fake buffer, plus the key map and the editor's install
  checks for this folder. They run with `uv run pytest`.
- `editor_tests/`: the plugin inside the real editor (wxPython). Keys are sent through the
  editor's key handler, as on a keyboard, and the tests use the editor's own GUI test
  fixtures. They run from an editor checkout that has the editor's dev environment
  (`uv sync`):

  ```
  cd <editor checkout>
  uv run python -m pytest -c <this repo>/editor_tests/pytest.ini <this repo>/editor_tests
  ```

  CI runs them in the **Vim in the editor** job (Windows) against a pinned editor tag.
