# Changelog — SQL Client (`sql_client`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `sql_client/vX.Y.Z`.

## [Unreleased]

## [0.3.0] - 2026-12-02

Needs Untitled 3000 **0.6.0** (plugin API 1.4: trusted folders). On 0.5.0 stay on 0.2.1.

### Security

What was possible: a repository's `.untitled/project.json` could define SQL connections
that the plugin used as soon as the folder was open, with no trust check.

- A project entry named like one of your connections (`"prod"`) **replaced it**, and your
  keychain password for `prod` — keyed by the name only — was sent to the host the project
  chose on the first connect (running a statement, expanding the Databases tree, picking it).
- A project's `options` went to the drivers as written: `local_infile` let a rogue MySQL
  server read any file of your computer; `read_default_file`, `init_command`,
  `unix_socket`, `hostaddr`, `passfile`, `service`, `host`, `password`, `sslkey` … too.
- Your ambient credentials — `MYSQL_PWD`, `~/.my.cnf`, `PGPASSWORD`, `~/.pgpass`, a libpq
  service, and on Windows your login's NTLM handshake (libpq answers a server's SSPI
  request) — were offered to project-defined hosts.
- Opening a `.sql` file (the warm-up of 0.2.1) resolved and opened a project's SQLite path
  with no click: a UNC path meant an outbound SMB connection with NTLM on Windows; a hostile
  `.db` in the repository was opened.

What changed:

- **Trust**: a project's connections and its `default_connection` are used only when the
  folder is trusted (*Project: Trust This Folder*). Otherwise they are not listed, never
  connected and never warmed up; a Problems entry on the project's `project.json` says the
  folder must be trusted, and the toolbar shows "unknown connection (the folder is not
  trusted)" for a tab that used one. Trusting / untrusting a folder takes effect at once (a
  tab whose connection goes closes its database session). Both settings are declared
  `"scope": "machine"`, so the editor itself holds them back in an untrusted folder too.
  Without a known project folder a project's connections are never used.
  *SQL: Choose Connection…* and *SQL: New Console* with the name of a connection that is
  not used say so instead of opening a tab for it.
- **No shadowing**: a project connection with the name of one of your connections
  (compared ignoring case) is **not used** — a Problems entry asks to rename it. A tab or
  `default_connection` that named it now gets your connection. A project's
  `default_connection` may only pick one of the project's own connections.
- **Passwords of project connections** are kept under their own keys, bound to the project
  folder, dialect, host, port, user, SQLite file and TLS options (`sslmode`,
  `sslrootcert`, `ssl_ca`, `ssl_verify_cert`, `ssl_disabled` …) — never your key of the
  same name. A project file that later points a connection elsewhere or weakens its
  encryption (say `sslmode: disable` after a pull) gets a new key, so the saved password
  is not sent; you are asked again.
  The password dialog says "(project connection)" and names the folder.
- **Options of project connections**: only an allow-list per dialect (PostgreSQL: TLS
  settings `sslmode`, `sslrootcert`, `sslcrl`, … , `connect_timeout`, `application_name`,
  `client_encoding`, keepalives, `target_session_attrs`; MySQL: `charset`, `collation`,
  `connect_timeout`, `read_timeout`, `write_timeout`, `ssl_ca`, `ssl_verify_cert`,
  `ssl_verify_identity`, `ssl_disabled`; SQLite: `create`, `timeout`); timeouts are clamped,
  certificate paths must lie inside the project. Anything else is dropped with a Problems
  entry naming the key. A PostgreSQL / MySQL project connection needs an explicit `host`
  (a host name or address) and `user` — the drivers would otherwise fill in the local
  server and your operating-system login name.
- **`local_infile` is refused everywhere**, your own settings included (PyMySQL never gets it,
  nor the `LOCAL_FILES` client flag); so is `autocommit` (the plugin sets it).
- **No ambient credentials for project connections**: no `MYSQL_PWD` or `~/.my.cnf`; libpq
  gets an explicit empty password (not `PGPASSWORD`), a password file that does not exist
  (not `~/.pgpass` / `PGPASSFILE`), `require_auth=!gss,!sspi` (no Windows / Kerberos sign-on),
  `gssencmode=disable` (no Kerberos handshake for GSSAPI encryption) and
  `sslcertmode=disable` (no client certificate); with `PGSERVICE` set in the environment a
  project connection is refused. This needs libpq 16 or newer (psycopg's binary package has
  it). Your own connections keep using these sources as documented.
- **SQLite paths of project connections** must lie inside the project: network paths
  (`\\server\share`, `//server/share`, `\\?\…`), absolute paths elsewhere, `..` out of the
  project and links (symbolic links, junctions) leading out are refused — checked on the
  text before anything touches the file system, then link by link before the file opens.
- The backend applies the same rules again, and user and project connections never share a
  session, a schema cache or a password.

What you need to do:

- Trust the folders whose connections you use (*Project: Trust This Folder*).
- Rename project connections that have the name of one of yours, and give every
  PostgreSQL / MySQL project connection a `host` and a `user` (the Problems pane lists
  what is not used).
- **Project connections ask for their password once more** after the update (their keys
  changed); your own connections keep their saved passwords.
- Project connections that relied on removed options, on `PGPASSWORD` / `~/.pgpass` /
  `MYSQL_PWD` / `~/.my.cnf`, on client certificates or on single sign-on: move them to your
  user settings.

### Changed

- **CSV export neutralises formulas**: a text (or a column name) starting with `=`, `+`,
  `-`, `@`, a tab or a carriage return is written with a leading `'`, so a spreadsheet shows
  it instead of running it. Numbers, dates and binary data are written as before (`-5` stays
  a number).
- The connection form's *Test connection* tests by the rules of where the connection goes;
  in an untrusted folder the form does not offer the project file (saving there would
  replace the connections the editor holds back).

### Fixed

- A connection option that the driver does not accept (or `autocommit`) is a connection
  error instead of an uncaught `TypeError`.
- MySQL / MariaDB schema-cache connections time out (30 s) instead of waiting for ever on a
  server that stops answering.
- The hover escapes column names and types from the server (they are no longer Markdown of
  their own).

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

[0.3.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/sql_client/v0.3.0
[0.2.1]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/sql_client/v0.2.1
[0.2.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/sql_client/v0.2.0
[0.1.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/sql_client/v0.1.0
