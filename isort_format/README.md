# isort (`isort_format`)

Sorts the imports of Python files in
[Untitled 3000](https://github.com/mstaniszczak/untitled3000) with **the project's own
[isort](https://github.com/PyCQA/isort)**, so the project's isort version and its
configuration (`pyproject.toml` `[tool.isort]`, `setup.cfg`, `.isort.cfg`, `tox.ini` …,
including `profile` and `skip`) apply.

- The **buffer** is sorted, unsaved edits included: it goes to isort's stdin
  (`isort --filename <file> -`). isort finds the project's configuration from the file's
  location. isort leaves a `--filename` that is not on disk unsorted, so for a file that
  was never saved the name is left out and the configuration comes from the project
  folder.
- The result is applied as a **minimal edit**: only the changed lines are replaced, all in
  **one undo step**, and carets and selections move with the text.
- It runs **in the background**. If you type while isort runs, the result is dropped and
  your text stays as it is. Run the command again.
- Failures change nothing: an error, a timeout or a missing isort shows a message in the
  status bar, and the details go to the Plugins log (**Plugins: Show Log**).

## Command

| Command | Id | What it does |
|---|---|---|
| **Python: Sort imports (isort)** | `isort_format.sort_imports` | Sort the imports of the active Python file. Enabled for Python files (`syntax == 'python'`). |

Bind it to a key in your keymap, e.g.
`{ "keys": ["ctrl+alt+o"], "command": "isort_format.sort_imports" }`.

## Settings

Set them in `settings.jsonc` (`"isort_format": { "timeout_s": 10 }`). To set them for one
project, use the `"settings"` object of `.untitled/project.json`:
`"settings": { "isort_format": { "on_save": false } }`.

| Setting | Default | Meaning |
|---|---|---|
| `isort_format.on_save` | `true` | Sort imports before each save (before black). Needs an editor with save participants (see below). |
| `isort_format.timeout_s` | `5` | Seconds isort may run. After that it is stopped and nothing changes. |
| `isort_format.extra_args` | `[]` | Extra arguments, e.g. `["--profile", "black"]`, or one string split like a shell would. |
| `isort_format.tool_path` | `""` | The isort to run instead of the lookup: a path (relative to the project), a command, or a list like `["python", "-m", "isort"]`. |

If the project also uses black, give isort the black profile in the project's config
(`[tool.isort] profile = "black"`), so the two tools agree.

## Which isort runs

The first match wins:

1. `isort_format.tool_path`, when set. If it cannot be found, that is an error, with no
   fallback.
2. The project interpreter from `.untitled/project.json` (`"python"`: an executable, a
   command, a venv folder such as `".venv"`, or `{"interpreter": …}`). isort runs from
   next to it.
3. The project's `.venv`, then `venv`.
4. `isort` on `PATH`.
5. `uvx isort` (or `uv tool run isort`) when [uv](https://docs.astral.sh/uv/) is
   installed. The first uvx run downloads isort and may need more than the default
   timeout.

**Requirements:** isort installed in the project (or on `PATH`), or uv for the fallback.
The plugin itself needs nothing beyond the editor.

### Projects in WSL

For a file under `\\wsl.localhost\<distro>\…` (or `\\wsl$\…`), isort runs **inside the
distribution**, with its Python and the project's Linux virtual environment. The lookup
there is `tool_path`, then the project interpreter, then `.venv/bin` / `venv/bin`, then
`PATH`, then `~/.local/bin`, then `uvx`. In a WSL project `tool_path` is a Linux path or
command.

## Sort on save

Sorting on save needs an editor version with **save participants** (plugin API 1.1, a
planned "before save, wait for the result" hook). With that version the plugin registers
itself with order 10, before **black** (order 20). The save always happens: if isort fails
or times out, the file is saved as it is and a message tells you why.

The current editor (plugin API 1.0) has no such hook, so only the command works there.
The plugin does not imitate on-save by re-saving after each save, because that would loop
and fight your edits.

## Notes

- Python files only (the editor's `python` syntax, or `.py`, `.pyi`, `.pyw`).
- A file with a non-UTF-8 coding declaration is not sorted.
- Line endings follow the file's first line.
- Plugin API 1.0 cannot read or restore the scroll position or folds. Replacing only the
  changed lines is what keeps them in practice.

## Install

See the [repository README](../README.md#install).

## License

MIT, see [LICENSE](../LICENSE).
