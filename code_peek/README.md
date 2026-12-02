# Code Peek (`code_peek`)

![The Peek pane next to a Python file: the caret on Circle shows the class from shapes.py, its method bodies folded, and its members](docs/images/overview.png)

A quick look at the definition of a **class, struct, enum, union, trait or interface** in
**Python, Go, Rust, C and C++** — highlighted, with method bodies folded — without leaving
the line you are on, and without a language server.

Needs Untitled 3000 **0.5.0** or later (plugin API 1.3).

## Getting set up

- **Editor**: Untitled 3000 0.5.0 or later (plugin API 1.3), on Windows, macOS or Linux.
- **Nothing to install per language**: the plugin parses the code itself. On first use the
  editor creates the plugin's own environment with `tree-sitter` and the Python, Go, Rust, C
  and C++ grammars from PyPI (once, needs the internet; wheels exist for Windows, macOS and
  Linux). No compiler, Go, Rust or language server is needed.
- **First steps**: open a project with `.py`, `.go`, `.rs`, `.c` / `.h` or `.cpp` files, run
  **Code Peek: Toggle Peek Pane** and put the caret on a class or struct name — the pane shows
  its skeleton. Hover a type name for the same in a tooltip, F12 to go to its definition.
  The plugin binds no keys of its own.

## Using it

1. **Open a project** (a folder) with `.py`, `.go`, `.rs`, `.c` / `.h` or `.cpp` files and
   open one of them. Without a project only the file's own folder is indexed (see
   [How it works](#how-it-works)).
2. **Show the Peek pane**: run **Code Peek: Toggle Peek Pane** from the command palette. It
   opens on the right and at once shows the type at the caret. The plugin binds no
   keys of its own; bind `code_peek.toggle_pane` in your key bindings if you use it often.
   The first time, the editor sets up the plugin's environment (tree-sitter and the
   grammars) before the first answer.
3. **Move the caret.** When it rests (150 ms) the pane shows a type (the screenshot at the
   top):
   - on a type name (`Shape` in `class Square(Shape)`, `var s Shape`, `impl Tr for P`): that
     type, wherever it is defined in the project;
   - anywhere else inside a type: the type around the caret;
   - neither: *No type at the caret.*

   The title is the kind, the name and the bases; below it the file and line (a click opens
   it), the skeleton with method bodies folded, then **Members**, **Defined elsewhere**,
   **Implements**, **Subtypes** and **Other definitions** — a click on a row opens it.
   📌 keeps the current type while you move around; a second click follows the caret again.
   Switching tabs updates the pane for the new tab.
4. **Hover** a type name: after the editor's hover delay (`lsp.hover_delay_ms`, 500 ms) a
   tooltip shows its skeleton (first 30 lines), bases and where it lives, next to a language
   server's hover if there is one. Ctrl+K Ctrl+I (*LSP: Show Hover Info*) shows it for the
   word at the caret.

   ![A hover on Circle: the class skeleton, its base Shape and shapes.py:20](docs/images/hover.png)
5. **F12** (*Go to Definition*) on a type name opens its definition; with several (the same
   name in more files, or a language server's answer too) the editor lists them. In Go and
   Rust files, which have no language server in the editor, this is the only F12 for types.

   ![F12 on Circle opened shapes.py at the class; the Peek pane shows it](docs/images/definition.png)
6. **Peek on demand**: with `code_peek.follow_caret` set to `false` the pane stays put while
   you move; **Code Peek: Peek Type at Caret** fills it for the caret's word and brings the
   pane forward.

Common settings, in **Preferences: Open User Settings** (all are listed under
[Settings](#settings)):

```jsonc
{
  "code_peek": {
    "follow_caret": false, // only Code Peek: Peek Type at Caret updates the pane
    "hover": false,        // keep F12 and the pane, no tooltip
    "max_files": 20000,    // a large project: index more of its files
  },
}
```

## What it does

- **Peek pane** (**Code Peek: Toggle Peek Pane**) follows the caret:
  - with the caret on a type name (`Shape` in `class Square(Shape)`, `var s Shape`,
    `impl Tr for P`), it shows that type from anywhere in the project; elsewhere it shows
    the type the caret is in;
  - the **skeleton**: the type's source with method bodies folded to `…` / `...`,
    highlighted;
  - its **members** (fields, methods, variants), the **methods defined elsewhere** (Go
    receivers in other files, Rust `impl` blocks, C++ `void A::f() {}`), the **traits** a
    Rust type implements, its **subtypes** (types whose bases name it) and **other
    definitions** of the same name; a click opens any of them;
  - 📌 keeps the current type while you move around.
- **Hover** on a type name: the skeleton (first 30 lines), its bases and where it lives.
- **Go to Definition** (F12) for type names. The editor merges these targets with a
  language server's; Go and Rust files have no server in the editor, so there this is the
  only F12 for types.

  ![A Rust struct in the Peek pane: its field, the methods of its impl blocks and the traits it implements (Shape, fmt::Display)](docs/images/rust.png)

| Language | Types | Bases / extras |
|---|---|---|
| Python | `class` (also nested and local ones) | base classes; methods, class attributes |
| Go | `type X struct`, `interface`, named types | embedded types; methods from any file of the project |
| Rust | `struct`, `enum`, `union`, `trait` | trait bounds; `impl` blocks and implemented traits |
| C | `struct`, `union`, `enum`, `typedef struct {…} T` | fields, enumerators |
| C++ | `class`, `struct`, `union`, `enum`, templates, nested types | base classes; out-of-class `A::f` |

Names are matched by their plain name (`ns::Shape` and `pkg.Shape` are `Shape`), within the
language (C and C++ together). Several definitions: the current file first, then its
folder.

## Commands

| Command | What it does |
|---|---|
| **Code Peek: Toggle Peek Pane** (`code_peek.toggle_pane`) | Show or hide the Peek pane |
| **Code Peek: Peek Type at Caret** (`code_peek.peek`) | Show the type at the caret in the pane (also with `follow_caret` off) |

## Settings

| Setting | Default | What it does |
|---|---|---|
| `code_peek.follow_caret` | `true` | The pane follows the caret |
| `code_peek.hover` | `true` | Hover on a type name shows its skeleton |
| `code_peek.definitions` | `true` | F12 finds type names |
| `code_peek.max_files` | `5000` | At most this many source files are indexed (not a positive number: 5000); user settings only, a project cannot raise it. Symlinks leading out of the project are not followed |

## How it works

The backend (`peek_backend/`, `env: "plugin"`, `requires`: `tree-sitter` and the Python,
Go, Rust, C and C++ grammars) parses the project's source files with tree-sitter
(`extract.py`): regular files up to 512 KB, without `.git`, `node_modules`, `target`, `build`,
`vendor` and hidden folders. Each file is read again only when its size or modification
time changes, at most every 5 seconds; the current file's unsaved text replaces its saved
one — up to 512 KB too: a bigger buffer is not sent, and the saved file stands in (when it
is under the limit). A request the editor gave up on (a timeout) stops the scan between
files; the next one carries on from the files already read.

**Without a project** (a loose file opened on its own) only the file's own folder is
indexed, not its subfolders: such a file often sits in the home folder, the Downloads
folder or a drive root, and walking everything below it would read the whole disk. Open
the folder as a project to index all of it.

The editor side (`main.py`) asks the backend when the caret rests for 150 ms
(`caret_moved`, and `text_changed` after an edit) while the pane is visible, and from the
hover and definition providers. Everything those requests need — the word at the caret,
the text, the settings — is read on the GUI thread first; the coroutine that waits for the
answer does not touch the editor API. Only `untitled3000.api` and the standard library are
imported there.

## Tests

`tests/code_peek/`: the extractor per language, the index (across files, methods
elsewhere, subtypes, unsaved text, the limit, the cache, cancellation, a file without a
project), the editor side on a fake editor with the real index (the view is not read while
a request runs, the debounce, the buffer limit), the install checks. `uv run pytest tests/code_peek`.
