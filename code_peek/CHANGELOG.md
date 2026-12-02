# Changelog — Code Peek (`code_peek`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `code_peek/vX.Y.Z`.

## [Unreleased]

## [0.1.1] - 2026-12-02

### Security
- The index no longer follows a symlink that leads out of the project folder (a repository
  could link to files elsewhere on the machine and have their symbols shown).
- `max_files` is a `"scope": "machine"` setting: a project's own settings cannot raise it.
- A failure while parsing one file (any exception, not only I/O errors) skips that file and
  is logged once, instead of stopping the whole scan.

## [0.1.0] - 2026-12-02

The first version. Needs Untitled 3000 0.5.0 (plugin API 1.3).

### Added

- A **tree-sitter index** of the project's Python, Go, Rust, C and C++ files in a backend
  in the plugin's own environment (`requires`: tree-sitter and the five grammars): classes,
  structs, enums, unions, traits, interfaces and Go named types, with their bases, members
  and a skeleton (the source with method bodies folded); methods defined elsewhere (Go
  receivers, Rust `impl` blocks, C++ `A::f`) and the traits a Rust type implements. Files
  are read again only when they change; the current file's unsaved text counts.
- The **Peek pane** (right) follows the caret: the type named at the caret anywhere in the
  project, else the type the caret is in — the skeleton highlighted, its members, methods
  defined elsewhere, implemented traits, subtypes and other definitions of the name; a
  click opens any of them; a pin keeps the current type.
- A **hover** on a type name with its skeleton, and **Go to Definition** (F12) for type
  names — merged with a language server's answers, and useful in Go and Rust files, which
  have none in the editor.
- **Code Peek: Toggle Peek Pane**, **Code Peek: Peek Type at Caret**; settings
  `code_peek.follow_caret`, `code_peek.hover`, `code_peek.definitions`,
  `code_peek.max_files`.
- The hover and definition providers and the pane read the view and the settings on the GUI
  thread and return a coroutine that only waits for the backend.
- The pane waits for the caret to rest (150 ms) and no longer hashes the whole buffer on
  every caret move; an edit (`text_changed`) asks again.
- Switching tabs drops a caret refresh still waiting for the tab left behind: the pane
  shows the new tab's type, never the old tab's word, and a waiting refresh runs only for
  the active view.
- A buffer over 512 KB is not sent to the backend; the saved file stands in.
- A cancelled request (the editor's timeout) stops the backend's scan between files.
- Without a project only the file's own folder is indexed, not its subfolders.
- The index reads regular files only (a named pipe or a device called `x.py` would block
  the scan), and at most 512 KB of each even when a file grew after it was measured.
- A `code_peek.max_files` that is not a positive number falls back to 5000 instead of
  failing every request.
- The hover's code fence is longer than any run of backticks in the skeleton.

[0.1.1]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/code_peek/v0.1.1
[0.1.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/code_peek/v0.1.0
