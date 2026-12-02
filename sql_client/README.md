# SQL Client (`sql_client`)

Run SQL against **PostgreSQL**, **MySQL / MariaDB** and **SQLite** from `.sql` files and SQL
consoles in [Untitled 3000](https://github.com/mstaniszczak/untitled3000). A **Databases
tree** shows what each connection holds; table and column names **complete as you type**;
results appear in a panel below the editor; a toolbar above it picks the connection; risky
statements ask before they run; passwords stay in the system keychain.

| Plugin version | Needs Untitled 3000 | Plugin API |
|---|---|---|
| next release (unreleased: trusted folders, see [Project connections and trust](#project-connections-and-trust)) | **0.6.0** | 1.4 |
| 0.2.0 – 0.2.1 | 0.5.0 | 1.3 |
| 0.1.0 | 0.4.0 | 1.2 |

Plugin API 1.4 adds trusted folders (`ctx.is_trusted`, the `trust_changed` event, settings
of the scope `"machine"`); 1.3 tree views, completion providers, the preview layout,
settings writes, file dialogs, diagnostics — on top of 1.2's plugin backends, web views,
secrets, preview providers, tab toolbars and per-tab state.

## Install

**Plugins: Install from URL…** with

```
https://github.com/mstaniszczak/untitled3000-plugins#sql_client
```

The editor creates the plugin's own Python environment while installing (progress in the
status bar): the database drivers **psycopg 3** (PostgreSQL), **PyMySQL** (MySQL / MariaDB)
and **sqlparse** — listed in `plugin.json` `requires`. SQLite comes with Python. Nothing is
installed into your projects.

## Connections

Connections live in the settings, `sql_client.connections` — a list. In your user settings
(**Preferences: Open Settings**):

```jsonc
"sql_client": {
  "connections": [
    { "name": "dev", "dialect": "postgresql", "host": "localhost", "database": "shop", "user": "app" },
    { "name": "prod", "dialect": "postgresql", "host": "db1.example.com", "database": "shop",
      "user": "reader", "read_only": true, "options": { "sslmode": "require" } },
    { "name": "legacy", "dialect": "mysql", "host": "10.0.0.5", "port": 3307, "database": "crm", "user": "crm" },
    { "name": "local", "dialect": "sqlite", "path": "data/app.db" }
  ]
}
```

| Field | |
|---|---|
| `name` | how the toolbar and the commands call it (case-sensitive) |
| `dialect` | `postgresql`, `mysql` (also for MariaDB) or `sqlite` |
| `host`, `port`, `database`, `user` | the server (port default 5432 / 3306) |
| `path` | SQLite: the database file — relative paths start at the project folder; `:memory:` works too |
| `read_only` | `true`: the session itself refuses writes (default `false`, see [Safety](#safety)) |
| `confirm_risky` | `false`: no confirmation before risky statements on this connection (default `true`) |
| `options` | driver options: PostgreSQL connection parameters (`sslmode`, `sslrootcert`, `options` …), PyMySQL arguments (`ssl_ca`, `charset`, `read_default_file` …), SQLite `create` (`true`: create a missing file; by default a missing file is an error, not a new empty database) and `timeout` (seconds to wait for a lock). Never `local_infile` (a MySQL server could read any file of your computer with it) or `autocommit` (the plugin sets it): both are refused with a warning |

**Never a password** — the plugin ignores one in the settings and warns about it.

### Project connections and trust

A project can add its own connections in `.untitled/project.json`:

```jsonc
{
  "settings": {
    "sql_client": { "connections": [ { "name": "local", "dialect": "sqlite", "path": "app.db" } ] }
  }
}
```

That file comes with the repository — anyone who can commit to it wrote it — so its
connections get less than yours:

- **Only in a trusted folder.** Until you run *Project: Trust This Folder*, a project's
  connections and its `default_connection` are not listed, never connected and never
  warmed up; the Problems pane says so on the `project.json` (the editor holds
  `sql_client.connections` and `sql_client.default_connection` back itself too: they are
  settings of the scope `"machine"`). Trusting or untrusting a folder takes effect at once.
- **Never in place of yours.** A project connection with the name of one of your
  connections (ignoring case) is not used; the Problems pane asks to rename it. A project's
  `default_connection` may pick only one of the project's own connections.
- **Their own passwords.** A project connection's password is kept under a key bound to the
  project folder and the server (dialect, host, port, user, the TLS options; the SQLite
  file) — so a project file that later weakens the encryption gets a new key — never under
  your connection's key, so a project cannot borrow your saved `prod` password by naming a
  connection `prod`. The password dialog says "(project connection)" and names the folder.
- **No credentials of your machine.** No `MYSQL_PWD`, no `~/.my.cnf`, no `PGPASSWORD`, no
  `~/.pgpass`, no libpq service (`PGSERVICE` set refuses the connection), no client
  certificate, no Kerberos handshake (`gssencmode=disable`) and no Windows / Kerberos single
  sign-on — only a password you type for it. (This uses libpq's `require_auth` and
  `sslcertmode`: libpq 16 or newer, which psycopg's binary package brings.) A PostgreSQL /
  MySQL project connection needs an explicit `host` and `user`, so the driver never fills in
  the local server or your login name.
- **Harmless options only**: PostgreSQL `sslmode`, `sslrootcert` (a file inside the project
  or `system`), `sslcrl`, `sslcrldir`, `sslsni`, `ssl_min_protocol_version`,
  `ssl_max_protocol_version`, `connect_timeout`, `application_name`, `client_encoding`,
  `keepalives*`, `tcp_user_timeout`, `target_session_attrs`; MySQL `charset`, `collation`,
  `connect_timeout`, `read_timeout`, `write_timeout`, `ssl_ca` (inside the project),
  `ssl_verify_cert`, `ssl_verify_identity`, `ssl_disabled`; SQLite `create`, `timeout`.
  Timeouts are kept in a sane range; any other option is dropped and named in the Problems
  pane. `host` must be a host name or an IP address (no socket path, list or network path).
- **Files inside the project.** A SQLite `path` (and a certificate path) is relative to the
  project folder or absolute inside it — not a network path (`\\server\share`,
  `//server/share`, `\\?\…`), not `..` out of the project, not through a symbolic link or
  junction that leads out. The text is checked before anything touches the file system, so
  a network path is never opened.

A connection that needs more — your `~/.pgpass`, a client certificate, a socket — belongs in
your user settings. After updating from 0.2.x, **project connections ask for their password
once more** (their keys changed); your own connections keep theirs.

### The connection form

**SQL: Add Connection…** (`sql.add_connection`) and **SQL: Edit Connection…**
(`sql.edit_connection`, this tab's connection or one you pick) open a form: name,
database (PostgreSQL / MySQL·MariaDB / SQLite), host, port, database, user, password (or the
SQLite file and *create the file when it is missing*), *read-only*, *confirm risky
statements*, driver options as JSON, and where to save it — **your user settings** or **this
project** (`.untitled/project.json`). **Test connection** connects with what the form says
(through the plugin's backend, by the rules of where it is saved) and shows the server's
version or the error. In a folder that is not trusted the form saves only to your user
settings.

Saving writes `sql_client.connections` through the editor, which edits the settings file in
place: its comments, its layout and everything else in it stay as they are (other entries of
the list too, also ones the plugin cannot use). Moving a connection between user and project
settings removes it from the other file. A settings file that is not valid JSON right now is
left alone (fix it first: the form says so). The password
goes to the system keychain, never into a file; leave the field empty to keep a saved one
(or tick *forget the saved password*). Renaming a connection, moving it between user and
project settings or pointing a project connection at another server in the form moves its
saved password along.

### Passwords

The first time a connection needs a password, the plugin asks for it (*Remember in the
system keychain* keeps it: Windows Credential Manager, the macOS Keychain, the Secret
Service on Linux — under `untitled3000/plugin/sql_client/<connection name>`). When a saved
password is refused, you are asked again.

Before asking, the drivers' own sources are used for **your own** connections when no
password is saved (never for a project's — see
[Project connections and trust](#project-connections-and-trust)): PostgreSQL's
`PGPASSWORD` and `~/.pgpass` (`%APPDATA%\postgresql\pgpass.conf` on Windows), MySQL's
`MYSQL_PWD` and the `[client]` section of `~/.my.cnf` (or `options.read_default_file`).

A connection name becomes the key of its password as it is, case-sensitive; characters the
keychain keys do not allow (spaces, non-ASCII letters, `:`) are written as `:` + 4 hex digits
(`Prod DB` → `Prod:0020DB`). A project connection's password has a key of its own,
`project::` + a hash of the project folder and the server.

## Running SQL

Open a `.sql` file, or **SQL: New Console** (`sql.new_console`) for an untitled SQL tab of a
connection you choose — the tab keeps its connection, also when the editor restarts (hot
exit and the session restore it).

| Key | Command | |
|---|---|---|
| **Ctrl+Enter** | **SQL: Run Statement** (`sql.run_statement`) | the statement at the caret, or every statement of the selection |
| **Ctrl+Shift+Enter** | **SQL: Run File** (`sql.run_file`) | every statement of the tab, one after another; the first error stops |
| | **SQL: Cancel** (`sql.cancel`) | cancel the running statement |
| | **SQL: Choose Connection…** (`sql.choose_connection`) | the connection of this tab |

Statements are split with sqlparse, so a `;` inside a string, a quoted name, a comment or a
PostgreSQL `$$ … $$` body does not end a statement. The statement *at the caret* is the one
whose text — or the line after its `;` — holds the caret; on a blank line it is the next
one. MySQL's client command `DELIMITER` is not supported (write each `CREATE PROCEDURE` as
one statement).

The keys work while the editor has the focus in a tab with SQL syntax. Every tab runs on its
**own database session** (its own connection): `BEGIN` … `COMMIT` in one tab does not mix
with another tab. Statements run in autocommit mode — a transaction is yours to begin and
end. A tab's session closes with the tab.

### The Databases tree

**View → Databases** (or `plugins.toggle_pane` with `{"pane": "sql_client.databases"}`)
shows a tree of every connection in a pane on the left — the editor's own tree control:
arrow keys, a filter box, the expanded rows kept across restarts:

- **connection** → **schema** (PostgreSQL schemas, MySQL databases; SQLite has none — its
  folders come right under the connection) →
- **Tables**, **Views**, **Materialized Views** (PostgreSQL), **Functions / Procedures**,
  **Sequences** (PostgreSQL, MariaDB) →
- a table's **Columns** (type, `PK`, `NOT NULL`, default), **Indexes** and **Foreign Keys**;
  a view's columns.

Each level is read when you first open it, from the [schema cache](#the-schema-cache) (a
connection with a password asks for it like a statement does). The right-click menu:

| Entry | Command | |
|---|---|---|
| *Select First 100 Rows* | **SQL: Select First 100 Rows** (`sql.select_rows`) | tables and views: `SELECT * … LIMIT 100`, appended to the active console of that connection (else its newest other console, brought to the front; else a new one) and run |
| *Open Console Here* | **SQL: Open Console Here** (`sql.open_console`) | a new console of the connection, set to the item's schema |
| *Copy Name* | **SQL: Copy Name** (`sql.copy_name`) | the name to the clipboard — schema-qualified for tables, views, functions and sequences, quoted where needed |
| *Insert Name at Caret* | **SQL: Insert Name at Caret** (`sql.insert_name`) | the same name into the active tab (double-clicking a column does it too) |
| *Show DDL* | **SQL: Show DDL** (`sql.show_ddl`) | the `CREATE` statement of a table, view, function, sequence or index in a new SQL tab: MySQL `SHOW CREATE …`, SQLite's own text, PostgreSQL's definitions — a PostgreSQL table's is put together from the catalog (columns, constraints, indexes, comment) |
| *Edit Connection…* | **SQL: Edit Connection…** | the connection form |
| *Refresh* | **SQL: Refresh Databases** (`sql.refresh_databases`) | read the connection's schema again (from the palette: every connection's) |

The commands also work from the palette on the tree's selected item. The tree is read again
after a statement that creates, drops, alters or renames something. The schema of a SQLite
`:memory:` connection is not shown (every connection has its own in-memory database). The
system databases of MySQL (`mysql`, `sys`, `information_schema`, `performance_schema`) are
left out unless the connection's own database is one of them.

### The toolbar

Above the editor of every SQL tab:

- **Connection** — the connections of the user and the project, and *Add connection…*.
  A new tab starts with `sql_client.default_connection`, else the only connection when
  there is one. The tab remembers its choice.
- **Database / schema** — PostgreSQL schemas (sets the `search_path`: the schema, then
  `public`), MySQL databases (`USE`), SQLite's attached databases. Filled once the tab has
  connected.
- **read-only** when the connection is read-only.
- **Run** / **Cancel**, and the connection's state (the server once connected, *running…*).
- **Results** — shows / hides the results panel (below).

### The results panel

Below the editor. The toolbar's **Results** toggle — or **SQL: Toggle Results**
(`sql.toggle_results`), or the editor's *View: Toggle Preview Panel* (Ctrl+K Ctrl+Alt+V) —
hides and shows it; the toggle is pressed while the panel is open. Running a statement opens
a hidden panel by itself. A tab opened for the first time starts with the panel as
`sql_client.results_panel` says (`"shown"`, the default, or `"collapsed"`); each tab keeps
its own layout afterwards, also across restarts.

- **one tab per result set** of the run, and **Messages**: each statement with rows
  returned or affected (and PostgreSQL's status, e.g. `UPDATE 3`), how long it took, and the
  errors;
- a **grid** that keeps only the rows on screen in the page, with **paging** (‹ ›;
  `sql_client.page_size` rows a page, 500); `NULL` in grey italics, binary values as hex with
  their size, dates and times in ISO 8601, numbers exactly as the database sent them (right
  aligned), long texts cut at 2000 characters (the export has them whole). Click a cell and
  press Ctrl+C to copy it;
- **CSV ▾** — export **all rows…** (streamed from the database to the file; never all in
  memory) or **this page…**, to a file you pick in the system's Save dialog (it starts in
  the project folder).
  UTF-8, `,` between fields (`sql_client.csv_delimiter`), quotes where needed, NULL as an
  empty field, binary data as `\x` + hex. A text (or column name) that starts with `=`,
  `+`, `-`, `@`, a tab or a carriage return is written with a `'` in front, so a
  spreadsheet shows it instead of running it as a formula (numbers stay as they are:
  `-5` is written `-5`).

PostgreSQL queries are read through a scrollable server-side cursor, so every page comes
from the server. MySQL and SQLite read forward: the rows read so far are kept for paging
back, at most `sql_client.max_rows` (100 000) — export to CSV for more. A MySQL / SQLite
result stays open for paging until the tab runs its next statement; the rows already read
stay visible after that (a CSV export of such a result runs the query again).

### Errors

An error stops the run, appears in Messages and is marked in the editor: a squiggle (a
diagnostic, like a language server's: in the **Problems** pane, F8 goes to it, it follows your
edits) and the error text below the line. PostgreSQL says where in the statement it went wrong (the word
there is marked); MySQL's `… at line N` marks that line; otherwise the statement's first
line. (Edits made while the statement ran leave the marks out — the positions no longer
fit.) The next run clears them.

### Completion while typing

The editor's completion list (as you type, or Ctrl+Space) offers names of the tab's
database:

- after `FROM`, `JOIN`, `INTO`, `UPDATE`, `TABLE` (and a `,` in a `FROM` list): the tables
  and views of the tab's schema (PostgreSQL: then `public`), and the schemas;
- `schema.` → its tables and views (and functions where an expression goes);
- `alias.` → the columns of that table of the statement — `select i.| from items i`
  works, the `FROM` may come after the caret; `table.` and `schema.table.` too;
- `INSERT INTO t (` → the columns of `t`;
- where an expression goes (`SELECT`, `WHERE`, `ON`, `SET`, `ORDER BY` …): the columns of
  the statement's tables, their aliases, functions (built-in per database and the
  schema's own) and keywords; at the start of a statement, keywords.

Names that need quotes are inserted quoted (`"Invoices"` on PostgreSQL, `` `my table` `` on
MySQL). The names come from the [schema cache](#the-schema-cache), so typing never waits for
the database; nothing is offered inside strings and comments. A connection with a password
completes names once a tab of it is connected (completion never asks for a password); a
SQLite file at once.

### Hover: the columns of a table

Resting the mouse on a table name (`items`, `public.items`) shows its columns and types,
from the same cache.

### The schema cache

The tree, the completion and the hover read the database's catalog through **one cache per
connection** in the plugin's backend, with a read-only connection of its own (never a tab's
session, so a running statement never blocks them). It is filled as needed — a schema's
objects when first shown or completed, a table's columns when first needed — and read again
after **SQL: Refresh Databases** and after a statement that creates, drops, alters or
renames something.

## Safety

**Read-only connections** (`"read_only": true`) are enforced by the database session, not
by guessing from the text: PostgreSQL `SET default_transaction_read_only = on`, MySQL
`SET SESSION TRANSACTION READ ONLY`, SQLite opens the file with `mode=ro`. Statements that
write fail with the database's own error. (A user who runs `SET
default_transaction_read_only = off` can still undo it on PostgreSQL — read-only protects
from mistakes, a database role without write rights protects from people.)

**Risky statements** on writable connections (unless `"confirm_risky": false`) ask
**before** anything runs. The confirmation shows each statement and why:

- `DELETE` or `UPDATE` **without a top-level `WHERE`** — with the number of rows it touches
  when the plugin can count them quickly (`SELECT COUNT(*)` of one plain table, at most 2
  seconds; with MySQL's `LIMIT n`: "up to n of N rows"). A `WHERE` inside a subquery, a
  string or a comment does not count; MySQL `UPDATE … JOIN … SET` and `DELETE … LIMIT`,
  PostgreSQL `DELETE … USING`, `WITH … DELETE` and data-modifying CTEs
  (`WITH d AS (DELETE …)`) are checked like any other;
- `DROP …`, `TRUNCATE`;
- a destructive `ALTER`: `DROP COLUMN` / `DROP <column>` / `DROP PARTITION`,
  `TRUNCATE PARTITION`, a type change (`ALTER COLUMN … TYPE`, MySQL `MODIFY` / `CHANGE`) —
  not `DROP DEFAULT`, `DROP NOT NULL`, `DROP CONSTRAINT` …;
- `MERGE … WHEN MATCHED THEN DELETE`;
- `EXPLAIN ANALYZE` of any of the above (it runs the statement);
- statements whose effect cannot be read from their text — `CALL`, `DO`, `EXEC(UTE)` — and
  statements the check does not know. They ask too: better one question too many.

A script (Run File, a selection) asks once, listing every flagged statement; nothing runs
until you choose **Run anyway**. Cancel (and Escape) runs nothing. Safe statements — queries,
`INSERT`, `CREATE`, `UPDATE`/`DELETE` with a `WHERE`, `SET`, transactions — never ask.
The check works on sqlparse's tokens, not on regular expressions.

**Cancel** asks the database to stop the statement (PostgreSQL's cancel request, MySQL
`KILL QUERY` from a second connection, SQLite's interrupt). A statement — or a driver — that
does not stop within 5 seconds ends with the plugin's **backend process**: every database
call of the plugin runs there, outside the editor, so a stuck driver never freezes the
editor. The backend starts again with the next statement; every SQL tab reconnects then
(their sessions, and open transactions, are gone).

## Settings

| Setting | Default | |
|---|---|---|
| `sql_client.connections` | `[]` | the connections (above) |
| `sql_client.default_connection` | `""` | the connection a new SQL tab starts with |
| `sql_client.page_size` | `500` | rows per page of the grid (10 to 10 000) |
| `sql_client.max_rows` | `100000` | rows kept for paging when the database reads forward only (MySQL, SQLite) |
| `sql_client.csv_delimiter` | `","` | the field separator of CSV exports |
| `sql_client.results_panel` | `"shown"` | the results panel of a SQL tab opened for the first time: `"shown"` or `"collapsed"` |

## Context keys

`sql_client.running` — true in a tab while its statement runs (the toolbar's Run / Cancel
use it; your key bindings may too).

## Not in 0.2.0

A query builder, ER diagrams, a transaction manager, editing results in the grid, more
databases.

## How it works

- `main.py` (+ `connections.py`, `positions.py`, `results.py`, `schema_tree.py`) runs in
  the editor and imports only the Python standard library and `untitled3000.api`.
- `backend/` is the plugin's **backend** (`plugin.json` `backends`): a separate Python
  process in the plugin's environment, spoken to with JSON-RPC. It splits statements,
  checks them, connects, runs, pages, cancels, exports and reads the schema.
- `web/` holds the pages: the results panel (a preview provider of the editor, below the
  editor, always shown) and the dialogs (connection form, confirmation).

## Tests

`tests/sql_client/` in the repository: the pure parts (splitting, the caret, the risk
table per dialect, error positions, settings layers and merge, CSV streaming, paging,
completion contexts), the plugin against fakes of the editor's API, and the backend — the
statements and the schema cache — against SQLite always, against PostgreSQL, MySQL and
MariaDB when `U3K_TEST_POSTGRES=postgresql://user:password@host:port/db` /
`U3K_TEST_MYSQL=mysql://user:password@host:port/db` / `U3K_TEST_MARIADB=mysql://…` name a
server (the CI's *Tests* workflow starts all three as service containers).
`editor_tests/test_sql_client_in_editor.py` runs the plugin in the real editor (editor
0.6.0) — running, cancel, consoles, the tree
loading lazily, completion after `alias.`, the Results toggle.
