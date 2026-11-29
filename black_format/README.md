# Black Formatter (`black_format`)

Formats Python files in [Untitled 3000](https://github.com/mstaniszczak/untitled3000) with
**the project's own [black](https://github.com/psf/black)**, so the project's black
version and its configuration (`pyproject.toml` `[tool.black]`, including
`force-exclude`) apply.

- The **buffer** is formatted, unsaved edits included: it goes to black's stdin
  (`black -q --stdin-filename <file> -`). The file name lets black find the project's
  configuration next to the file.
- The result is applied as a **minimal edit**: only the changed lines are replaced, all in
  **one undo step**, and carets and selections move with the text (a caret on a line that
  was only re-spaced stays next to the same character).
- It runs **in the background**. If you type while black runs, the result is dropped and
  your text stays as it is. Run the command again.
- Failures change nothing: a syntax error (black's exit code 123), a timeout, a missing
  black or any other error shows a message in the status bar, and the details (command
  line, black's output) go to the Plugins log (**Plugins: Show Log**).

## Command

| Command | Id | What it does |
|---|---|---|
| **Python: Format with black** | `black_format.format_file` | Format the active Python file. Enabled for Python files (`syntax == 'python'`). |

Bind it to a key in your keymap, e.g.
`{ "keys": ["ctrl+alt+f"], "command": "black_format.format_file" }`.

## Settings

Set them in `settings.jsonc` (`"black_format": { "timeout_s": 10 }`). To set them for one
project, use the `"settings"` object of `.untitled/project.json`:
`"settings": { "black_format": { "on_save": false } }`.

| Setting | Default | Meaning |
|---|---|---|
| `black_format.on_save` | `true` | Format before each save. Needs an editor with save participants (see below). |
| `black_format.timeout_s` | `5` | Seconds black may run. After that it is stopped and nothing changes. |
| `black_format.extra_args` | `[]` | Extra arguments, e.g. `["--preview"]`, or one string split like a shell would. |
| `black_format.tool_path` | `""` | The black to run instead of the lookup: a path (relative to the project), a command, or a list like `["python", "-m", "black"]`. |

## Which black runs

The first match wins:

1. `black_format.tool_path`, when set. If it cannot be found, that is an error, with no
   fallback.
2. The project interpreter from `.untitled/project.json` (`"python"`: an executable, a
   command, a venv folder such as `".venv"`, or `{"interpreter": …}`). black runs from
   next to it (`Scripts\black.exe` / `bin/black`).
3. The project's `.venv`, then `venv`.
4. `black` on `PATH`.
5. `uvx black` (or `uv tool run black`) when [uv](https://docs.astral.sh/uv/) is
   installed. The first uvx run downloads black and may need more than the default
   timeout, so run it once by hand or raise `timeout_s`.

**Requirements:** black installed in the project (or on `PATH`), or uv for the fallback.
The plugin itself needs nothing beyond the editor.

### Projects in WSL

For a file under `\\wsl.localhost\<distro>\…` (or `\\wsl$\…`), black runs **inside the
distribution**, with its Python and the project's Linux virtual environment. The plugin
starts it with `wsl.exe -d <distro>` in the project folder and translates the paths.
Inside the distribution the lookup is `tool_path`, then the project interpreter, then
`.venv/bin` / `venv/bin`, then `PATH`, then `~/.local/bin`, then `uvx`. In a WSL project
`tool_path` is a Linux path or command.

## Format on save

Formatting on save needs an editor version with **save participants** (plugin API 1.1, a
planned "before save, wait for the result" hook). With that version the plugin registers
itself with order 20, after **isort** (order 10), so imports are sorted first and black
has the last word. The save always happens: if black fails or times out, the file is saved
as it is and a message tells you why.

The current editor (plugin API 1.0) has no such hook, so only the command works there.
The plugin does not imitate on-save by re-saving after each save, because that would loop
and fight your edits.

## Notes

- Python files only (the editor's `python` syntax, or `.py`, `.pyi`, `.pyw`). For `.pyi`
  files black uses its stub style.
- A file with a non-UTF-8 coding declaration (`# -*- coding: latin-1 -*-`) is not
  formatted.
- Line endings follow the file's first line (as black does).
- Plugin API 1.0 cannot read or restore the scroll position or folds. Replacing only the
  changed lines is what keeps them in practice.

## Install

See the [repository README](../README.md#install).

## License

MIT, see [LICENSE](../LICENSE).
