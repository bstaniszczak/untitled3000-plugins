# Changelog — Black Formatter (`black_format`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `black_format/vX.Y.Z`.

## [0.1.0] - 2026-11-29

### Added

- Command **Python: Format with black** (`black_format.format_file`): formats the buffer
  with the project's black through stdin / stdout (`--stdin-filename` finds the project's
  config). The result is applied as one undo step that replaces only the changed lines and
  keeps carets and selections.
- Tool lookup: `tool_path` setting → project interpreter from `.untitled/project.json` →
  `.venv` / `venv` → `PATH` → `uvx black`.
- Files in WSL projects are formatted inside the distribution.
- Background run with a timeout (the process tree is killed). The result is dropped if the
  buffer changed meanwhile. Errors, syntax errors and timeouts change nothing.
- Settings `on_save`, `timeout_s`, `extra_args`, `tool_path`.
- Format on save through save participants (order 20, after isort), active only in an
  editor that provides them (plugin API 1.1). On API 1.0 the command works.

[0.1.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/black_format/v0.1.0
