# OCP CAD Preview (`ocp_cad_preview`)

A live 3D preview for **CadQuery** and **build123d** scripts in
[Untitled 3000](https://github.com/mstaniszczak/untitled3000) — the panels of CQ-editor
(objects, workplane inspector, variables, console, log) next to a full editor.

**Work in progress** — not released yet. Needs **Untitled 3000 0.4.0** (plugin API 1.2).

The script runs in your **project's** Python environment (`.untitled/project.json`
`"python"`, else `.venv` / `venv`; also inside WSL or the project's Docker container), with
your own CadQuery or build123d (Python 3.11–3.14). Nothing is installed into the project.
CadQuery 2.8 and build123d 0.13 need different OCP versions, so they cannot share one
environment.

Install: `https://github.com/mstaniszczak/untitled3000-plugins#ocp_cad_preview` with
**Plugins: Install from URL…** (once released).

## Using it

Open a Python file that imports `cadquery` or `build123d` and run **CAD: Show 3D Preview**
(or **View: Toggle Side-by-Side Preview**, Ctrl+K Ctrl+Shift+V): the 3D view opens next to
the editor and the script runs. Then it runs again **every time you save** the file, and on
**CAD: Run** (Ctrl+Alt+R; unsaved changes too). In the script call `show_object(obj,
name=…)` (CQ-editor style) or `show(…)` (ocp_vscode style); `debug(…)`,
`log(…)` and `rand_color()` are there too.

- A Python file that imports neither library is **not run**: its preview says so.
- A run that fails keeps the previous model on screen, **greyed out**, with the error; the
  line of the error (the innermost frame in your script) gets a squiggle and the message
  below it, and the **Problems** tab of the Log pane lists the frames (a click opens the
  file at the line).
- A script that hangs: **CAD: Cancel** (Ctrl+Alt+K) stops it — the CAD backend (a process in
  your project's environment) is restarted, the model stays. After
  `ocp_cad_preview.run_timeout` seconds this happens by itself.
- The camera stays where it was across runs (the first run of a tab fits the model;
  `ocp_cad_preview.fit_automatically` fits after every run) and comes back with the tab
  after a restart.
- **CAD: New Script…** opens a small CadQuery or build123d script to start from.

### The 3D view

The view is [three-cad-viewer](https://github.com/bernhard-42/three-cad-viewer) 5.2.1 with
its own toolbar: fit / reset, the views (iso, front, back, top, bottom, left, right),
orthographic / perspective, grid, axes, transparent, black edges, explode, the **measure**
tools (distance, properties), the **select** tool, and on the left its tree of objects and
the **clipping** tab (three section planes with sliders). Keys work when the view has the
focus (its help, `h`, lists them). The colours follow the editor's theme. Studio mode is
off: its environment maps come from the internet, which plugin pages never reach.

**Picking** works the way three-cad-viewer does it:

- a **click on an object in the viewer's tree** (or in the Objects pane) selects the object:
  the editor jumps to its `show_object` line;
- a **double click on a face, edge or vertex** in 3D identifies it: a panel shows its kind,
  geometry type, centre, normal or axis and size, and **selector hints** — selectors that
  were *verified* on the shown object to pick exactly that element, simplest first
  (`.faces(">Z")`, `.edges("|Z").edges(">X")`, `.faces().sort_by(Axis.Z)[-1]` …) — with
  **Copy** and **Insert at caret**. The **index** form (`.faces()[6]`) is shown too, marked
  *fragile*: it changes as soon as the model does. The topology filter in the toolbar (or
  the keys `a` `v` `e` `f` `s`) chooses what a double click picks;
- the **Select tool** collects several elements (click; Backspace removes the last, Escape
  all): the panel then shows them all and hints that select exactly that set;
- the **measure tools** show the value from the mesh at once and replace it with the exact
  one from the B-rep (BRepExtrema / GProp) when the backend answers.

### Panes

Each pane can be shown and hidden (the *View* menu, **Plugins: Toggle Pane…**, the `CAD:
Toggle … Pane` commands), docked, floated or stacked like the editor's own panes; the editor
keeps their layout. The panes listed in `ocp_cad_preview.auto_open_panes` (Objects and Log)
open by themselves the first time a CAD preview is shown in an editor session. They show the
CAD tab you used last.

- **CAD Objects** — the shown objects as a tree (assembly parts under their assembly). Per
  object: display mode (*default*, *shaded*, *wireframe*, *transparent*, *hidden*), colour,
  alpha, **only** (hide all others), **reset**; above them a global mode for every object
  (*per object*, *all shaded*, *all wireframe*, *all transparent*), **Show all**, **Axes**,
  **Clear current** / **Clear all** (until the next run) and **Export…** (the selected
  objects; Ctrl+click selects several). A click selects the object in 3D and jumps to its
  `show_object` line. With `ocp_cad_preview.preserve_properties` the choices survive runs.
- **CAD Inspector** — a variable of the last run (typed, or the one at the caret: **CAD:
  Inspect Variable at Caret**): a CadQuery Workplane's stack (every step with its objects and
  plane) or a build123d ShapeList / builder. A click on a step or an object highlights it in
  3D.
- **CAD Variables** — the script's variables after the last run (name, type, value); CAD
  objects can be **shown** (`show_object` in the console) or **inspected**.
- **CAD Console** — Python in the namespace of the last run (blocks continue with `...`),
  Up / Down for the history (kept), Tab completes; `show_object(…)` from here updates the
  preview.
- **CAD Log** — the script's output (`print`, `log()`, warnings, stderr) and the plugin's own
  messages, filtered by level, **Clear**; the **Problems** tab: the last run's error with its
  frames.

### Export and screenshots

**CAD: Export…** (or **Export…** in the Objects pane) writes the shown objects — or the
selected ones — as **STEP**, **STL** (binary or text), **3MF**, **BREP**, **glTF** (`.glb`),
**SVG** (a projection) or **DXF** (a section), through the library's own exporters. A small
dialog asks for the format and the file; a relative name goes next to the script.
**CAD: Save Screenshot…** saves a PNG of the view the same way.

## Commands

| Command | Id | Key |
|---|---|---|
| CAD: Run | `cad.run` | Ctrl+Alt+R (Python tabs) |
| CAD: Cancel | `cad.cancel` | Ctrl+Alt+K (while a script runs) |
| CAD: Show 3D Preview | `cad.show_preview` | |
| CAD: Export… | `cad.export` | |
| CAD: Save Screenshot… | `cad.screenshot` | |
| CAD: Inspect Variable at Caret | `cad.inspect_at_caret` | |
| CAD: Clear Preview | `cad.clear` | |
| CAD: New Script… | `cad.new_script` | |
| CAD: Fit View | `cad.view_fit` | |
| CAD: Reset View | `cad.view_reset` | |
| CAD: View Isometric | `cad.view_iso` | |
| CAD: View Top | `cad.view_top` | |
| CAD: View Bottom | `cad.view_bottom` | |
| CAD: View Front | `cad.view_front` | |
| CAD: View Back | `cad.view_back` | |
| CAD: View Left | `cad.view_left` | |
| CAD: View Right | `cad.view_right` | |
| CAD: Display Shaded | `cad.mode_shaded` | |
| CAD: Display Wireframe | `cad.mode_wireframe` | |
| CAD: Display Transparent | `cad.mode_transparent` | |
| CAD: Display per Object | `cad.mode_per_object` | |
| CAD: Toggle Orthographic / Perspective | `cad.toggle_projection` | |
| CAD: Toggle Grid | `cad.toggle_grid` | |
| CAD: Toggle Axes | `cad.toggle_axes` | |
| CAD: Toggle Section Planes | `cad.toggle_sections` | |
| CAD: Measure Distance | `cad.tool_distance` | |
| CAD: Measure Properties | `cad.tool_properties` | |
| CAD: Select Tool | `cad.tool_select` | |
| CAD: Toggle Objects Pane | `cad.toggle_objects` | |
| CAD: Toggle Inspector Pane | `cad.toggle_inspector` | |
| CAD: Toggle Variables Pane | `cad.toggle_variables` | |
| CAD: Toggle Console Pane | `cad.toggle_console` | |
| CAD: Toggle Log Pane | `cad.toggle_log` | |

The main ones are in the **CAD** menu too. Bind others in your keymap, e.g.
`{"keys": ["ctrl+k", "5"], "command": "cad.view_iso"}`.

## Settings

In `settings.jsonc` under `"ocp_cad_preview": {…}` (or a project's `.untitled/project.json`
`"settings"`):

| Setting | Default | |
|---|---|---|
| `run_on_save` | `true` | run the script when its tab is saved (while its preview is open) |
| `run_timeout` | `120` | seconds before a run is stopped and the backend restarted (0: no limit) |
| `clear_before_run` | `true` | each run replaces the objects; `false` keeps earlier ones it does not show again (stale) |
| `preserve_properties` | `true` | keep the per-object mode / colour / alpha across runs |
| `fit_automatically` | `false` | fit the view after every run (else only the first) |
| `default_mode` | `"shaded"` | `"shaded"`, `"wireframe"` or `"transparent"` |
| `transparency` | `0.5` | opacity of transparent objects |
| `deviation` | `0.1` | tessellation: largest distance mesh ↔ surface (model units) |
| `angular_tolerance` | `0.2` | tessellation: largest angle between facets (radians) |
| `projection` | `"ortho"` | `"ortho"` or `"perspective"` for a new preview |
| `control` | `"orbit"` | `"orbit"` (turntable) or `"trackball"` |
| `grid` | `false` | the XY grid in a new preview |
| `axes` | `false` | the axes in a new preview |
| `edge_color` | `"#707070"` | colour of the edges |
| `default_color` | `"#e8b024"` | colour of objects shown without one |
| `auto_open_panes` | `["objects", "log"]` | panes that open the first time a preview is shown in a session |

## Development

The plugin has three parts: the **shim** (`main.py` + the pure modules `model.py`,
`scripts.py`, `settings.py`, `exports.py`; standard library and `untitled3000.api` only),
the **backend** (`backend/`, run in the project's environment; its protocol is the docstring
of `backend/server.py`) and the **pages** (`web/`).

- `web/viewer.html` / `viewer.js` — the 3D preview; `web/tcv_adapter.js` is the only module
  that talks to three-cad-viewer (vendored, exact version and integrity in
  `web/vendor/three-cad-viewer/VERSION.json`), `web/viewer_logic.js` the pure helpers (paths,
  picks, display plans, exact measurements) tested under node.
- `web/objects|inspector|variables|console|log.html` — the panes; `web/save.html` — the
  export / screenshot dialog (API 1.2 has no save dialog).

Messages between the shim and the 3D page (`kind`):

| Shim → page | Page → shim |
|---|---|
| `config {config}` · `model {run, model, styles, override, removed, fit}` · `styles {styles, override, removed}` · `status {state, summary, has_model}` · `not_cad {on, message}` · `action {action}` · `highlight {paths}` · `overlay {model}` · `pick_info {picks, info \| error \| pending}` · `measure_result {tool, seq, picks, center, result \| error}` · `screenshot {id}` | `hello {webgl2, version, error}` · `rendered {run, ok, error}` · `pick {path, component, object, point}` · `selection {picks}` · `measure {tool, seq, picks, center}` · `insert {code}` · `copied {code}` · `screenshot {id, data_url \| error}` · `run` · `cancel` |

Paths in messages are the backend's (`/plate`, `/plate/faces/faces_6`); the page maps them to
the viewer's tree under the model's root group. Each pane sends `hello` when it loads and gets
a full snapshot. Tests: `tests/ocp_cad_preview/` (pure modules, the shim against API fakes,
the page's logic under node) and `editor_tests/test_ocp_cad_preview_in_editor.py` (the real
editor and web view: three-cad-viewer under the editor's CSP, WebGL 2, a recorded model,
picks), run on CI.
