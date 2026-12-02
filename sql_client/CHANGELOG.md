# Changelog — SQL Client (`sql_client`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `sql_client/vX.Y.Z`.

## [Unreleased]

## [0.2.1] - 2026-12-02

### Fixed

- The first completion after the editor starts (or after the backend restarts) is no longer
  lost: opening a SQL tab now starts the backend and connects its schema cache in the
  background, so the first `.` or Ctrl+Space already lists tables and columns instead of
  nothing.

## [0.2.0] - 2026-12-01

Needs Untitled 3000 0.5.0 (plugin API 1.3).

### Added

- The **Databases tree** (plugin API 1.3 tree views; *View → Databases*): connection →
  schema / database → Tables, Views, Materialized Views, Functions / Procedures, Sequences →
  a table's Columns, Indexes and Foreign Keys, read lazily from the schema cache. Its
  context menu: **SQL: Select First 100 Rows**, **SQL: Open Console Here**, **SQL: Copy
  Name**, **SQL: Insert Name at Caret**, **SQL: Show DDL**, **SQL: Edit Connection…** and
  **SQL: Refresh Databases**; the tree is read again after a DDL statement. Copy Name
  uses the editor's clipboard (`ctx.clipboard`); Select First 100 Rows brings the
  connection's console to the front (`View.activate`).
- **Completion while typing** (plugin API 1.3 completion providers): tables and views after
  `FROM` / `JOIN` / `INTO` / `UPDATE` / `TABLE`, a schema's objects after `schema.`, the
  columns of a table after `alias.` (aliases of the statement resolved, also when `FROM`
  comes after the caret), the columns of `INSERT INTO t (`, columns, functions and
  keywords per database where an expression goes. Never asks for a password and never
  waits for the database.
- A **schema cache** per connection in the backend (its own read-only connection) that feeds
  the completion and the hover; it is read again after a statement that creates, drops,
  alters or renames something.
- A **Results** toggle in the SQL tab toolbar and **SQL: Toggle Results**
  (`sql.toggle_results`): shows / hides the results panel, pressed while it is open (kept in
  sync with the editor's own keys and bar). Setting `sql_client.results_panel` (`"shown"` /
  `"collapsed"`) for tabs opened for the first time.

### Changed

- An SQL error is a diagnostic (plugin API 1.3): listed in the Problems pane, reached with
  F8, its squiggle follows edits; the error text below the line stays.
- CSV export: the results panel's **CSV ▾** offers *All rows…* / *This page…* and the file is
  picked in the system's **Save dialog** (`Window.save_file_dialog`, plugin API 1.3; it asks
  before replacing a file) instead of a path typed into the plugin's own export dialog,
  which is gone.
- Connections are read layer by layer through the editor (`ctx.settings.inspect`, plugin
  API 1.3) and the connection form saves through its settings writer
  (`ctx.settings.set` / `unset`), which keeps the files' comments and layout. The plugin no
  longer reads or edits the settings files itself (its JSONC editor and its copy of the
  editor's configuration folder rules are gone). A file that is not valid JSONC is left
  alone and the form says so.
- Running a statement expands a collapsed results panel through the plugin API
  (`PreviewProvider.show`) — also in a tab that is not the active one, and never collapses
  an open one.
- The hover over a table name reads the schema cache: it works for SQLite before anything
  ran and understands `schema.table`.

## [0.1.0] - 2026-11-30

The first release. Needs Untitled 3000 0.4.0 (plugin API 1.2).

### Added

- PostgreSQL (psycopg 3), MySQL / MariaDB (PyMySQL) and SQLite, in the plugin's own
  environment; every database call runs in the plugin's backend process, so a stuck driver
  never freezes the editor.
- Connections in `sql_client.connections` (user settings and a project's
  `.untitled/project.json`; a project entry wins by name), never with a password.
- **SQL: Add Connection…** / **SQL: Edit Connection…**: a form with *Test connection*; it
  writes the user or project settings in place (comments kept) and keeps the password in the
  system keychain (`ctx.secrets`, one key per connection name). Without a saved password,
  `PGPASSWORD` / `~/.pgpass` and `MYSQL_PWD` / `~/.my.cnf` are used before you are asked.
- **SQL: Run Statement** (Ctrl+Enter: the statement at the caret or the selection),
  **SQL: Run File** (Ctrl+Shift+Enter), **SQL: Cancel**, **SQL: New Console** (an untitled
  SQL tab that keeps its connection across restarts), **SQL: Choose Connection…**.
- The results panel below SQL tabs: a tab per result set and Messages, a virtual grid with
  paging (PostgreSQL through a scrollable server-side cursor), NULL / binary / dates shown
  distinctly, CSV export of a page or of all rows (streamed).
- A toolbar above SQL tabs: connection, database / schema, read-only flag, Run / Cancel.
- SQL errors marked in the editor (squiggle and annotation) at PostgreSQL's position,
  MySQL's line, or the statement's first line.
- Read-only connections enforced by the session; a confirmation before risky statements
  (DELETE / UPDATE without WHERE with a row count, DROP, TRUNCATE, destructive ALTER,
  unknown statements) on writable connections.
- Hovering a table name shows its columns.
- Settings `connections`, `default_connection`, `page_size`, `max_rows`, `csv_delimiter`;
  context key `sql_client.running`.

[0.2.1]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/sql_client/v0.2.1
[0.2.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/sql_client/v0.2.0
[0.1.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/sql_client/v0.1.0
