# OCP CAD Preview (`ocp_cad_preview`)

A live 3D preview for **CadQuery** and **build123d** scripts in
[Untitled 3000](https://github.com/mstaniszczak/untitled3000) — the panels of CQ-editor
(objects, workplane inspector, variables, parameters, console, log) next to a full editor.

Version 0.2.0 needs **Untitled 3000 0.5.0** (plugin API 1.3: file watching, debug sessions,
diagnostics, host services, save dialogs). On Untitled 3000 0.4.0 use
`ocp_cad_preview/v0.1.0`.

The script runs in your **project's** Python environment (`.untitled/project.json`
`"python"`, else `.venv` / `venv`; also inside WSL or the project's Docker container), with
your own CadQuery or build123d (Python 3.11–3.14). Nothing is installed into the project.
CadQuery 2.8 and build123d 0.13 need different OCP versions, so they cannot share one
environment.

Install: `https://github.com/mstaniszczak/untitled3000-plugins#ocp_cad_preview` with
**Plugins: Install from URL…**.

## Using it

> **Trusted folders.** The preview *runs* your script (CadQuery / build123d). On its own — the
> first preview, run on save, autoreload — it does so only for a file in a folder the editor
> trusts (*Project: Trust This Folder*, Untitled 3000 0.6.0; an older editor has no trust, so nothing
> runs on its own there). Otherwise the pane says "Not run: the file is outside a trusted
> folder"; *CAD: Run* runs it once.

Open a Python file that imports `cadquery` or `build123d` and run **CAD: Show 3D Preview**
(or **View: Toggle Side-by-Side Preview**, Ctrl+K Ctrl+Shift+V): the 3D view opens next to
the editor and the script runs. Then it runs again **every time you save** the file, on
**CAD: Run** (Ctrl+Alt+R; unsaved changes too), and when **another program changes** the
script or a module of your project that the script imported (*autoreload*, like CQ-editor's
"watch imported modules": `ocp_cad_preview.autoreload`, `ocp_cad_preview.watch_imports`). In
the script call `show_object(obj, name=…)` (CQ-editor style) or `show(…)` (ocp_vscode
style); `debug(…)`, `log(…)` and `rand_color()` are there too. **CAD: Debug Script** (an explicit command, like **CAD: Run**, so it runs the file whatever the folder's trust) runs it
under the editor's debugger ([below](#debugging-a-script)).

- The 3D preview is there only for Python files that import `cadquery` or `build123d`: on
  other Python files *View: Toggle Preview* says there is no preview.
- A run that fails keeps the previous model on screen, **greyed out**, with the error. The
  error is a **problem** like a language server's: a squiggle on the line (the innermost
  frame in your script — and in the module of your project that raised it, when that is
  another file), the dot in the gutter, the hover, **F8** / Shift+F8 and the editor's
  **Problems** pane (source `cad`). The **Problems** tab of the Log pane lists all the
  frames (a click opens the file at the line). Paths of a script that runs in WSL or a
  Docker container are mapped to the editor's.
- A script changed on disk by another program while its tab has unsaved changes is not run
  (the editor asks what to do with the file first).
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
open by themselves the first time a CAD preview is ever shown; afterwards they stay as you
leave them. They show the CAD tab you used last; a hidden pane gets no updates and catches
up when it is shown.

The panes **follow the active tab** (`ocp_cad_preview.panes_follow_tab`, on by default):
when a tab that is not a CadQuery / build123d script becomes the active one — another
language, or Python that imports neither — the CAD panes that are shown are hidden (also
those stacked behind another pane in a dock), and when a CAD script is the active tab again
exactly those come back. Only a switch between a CAD script and another tab does that (from
one CAD script to another, or between two other tabs, nothing moves), so your own choices
stay: a pane you hide on a CAD script stays hidden, a pane you show on another tab stays
shown until the next such switch. What was hidden is remembered per project: closed on
another tab, the editor shows those panes again with the first CAD script after a restart
(panes you closed yourself stay closed). A Python file that gets its `import cadquery` /
`build123d` is followed when it runs. Like the preview's bar (*Edit* | *3D*), the panes go
by the imports in the first 64 KB of the file; `CAD: …` commands on Python that is not a CAD
script say so in the status bar and run nothing.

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
  objects can be **shown** (`show_object` in the console) or **inspected**. While the
  debugger is stopped: the stopped frame's locals (CAD ones **select** their object in 3D).
- **CAD Console** — Python in the namespace of the last run (blocks continue with `...`),
  Up / Down for the history (kept), Tab completes; `show_object(…)` from here updates the
  preview. While the debugger is stopped it evaluates in the stopped frame.
- **CAD Log** — the script's output (`print`, `log()`, warnings, stderr) and the plugin's own
  messages, filtered by level, **Clear**; the **Problems** tab: the last run's error with its
  frames.
- **CAD Parameters** — like CQ-editor's parameters: the script's module-level constants
  assigned literally (`width = 80.0`, `holes = 4`, `chamfer = True`, `label = "A1"`,
  `length, width = 80.0, 60.0`, `n: int = 3`; not names starting with `_`, not inside
  blocks). Change a value and the script **runs with it** — the file stays as it is, the
  changed names are bold, the Log says `Run part.py (cadquery) with width=100.0`; **reset**
  (one, or **Reset all**, **CAD: Reset Parameters**) goes back to the script's values.
  **Write to code** (**CAD: Write Parameters to Code**) puts the changed values into the
  script, replacing their literals in one undo step. The values are kept per tab until the
  editor closes; a parameter that is gone from the script, or of another type now, is
  dropped. The debugger runs the file as saved (the values apply to runs).

### Export and screenshots

**CAD: Export…** (or **Export…** in the Objects pane) writes the shown objects — or the
selected ones — as **STEP**, **STL** (binary or text), **3MF**, **BREP**, **glTF** (`.glb`),
**SVG** (a projection) or **DXF** (a section), through the library's own exporters. The
system's save dialog asks for the file; its **file type** chooses the format (a name typed
without a suffix gets the type's). It opens next to the script — later in the folder, and
with the format, you used last in the project. STL is written binary
(`ocp_cad_preview.export_stl_binary`: `false` for text STL); `.glb` is binary glTF, `.gltf`
the text form. **CAD: Save Screenshot…** saves a PNG of the view, of any size, the same way.

## Debugging a script

**CAD: Debug Script** (also in the *CAD* menu) runs the tab's script — as saved — under the
editor's **debugger** with the project's Python (the editor brings debugpy; nothing is
installed into the project). Set breakpoints in the gutter as usual; stepping, the call
stack, the Debug Console and *Debug: Stop* are the editor's own Debug UI. At **every stop**:

- the 3D preview shows what the script showed so far (`show_object`, `show`, `debug`)
  **plus the CAD objects among the stopped frame's local variables** — tessellated inside
  the debugged program, marked *debug: local* in CAD Objects (at most 50 of them; a frame
  whose objects would make a model over 64 MB shows the shown ones only);
- **CAD Variables** lists the frame's locals (from the debugger); the CAD ones **select**
  their object in 3D or open in the **Inspector**;
- picks, selector hints, measurements and export work on what the stop shows, and **CAD
  Console** evaluates in the stopped frame.

When the session ends (the script finished, failed, or *Debug: Stop* / **CAD: Cancel**), the
objects the whole run showed stay on screen; an error is a problem as after a normal run.
While a script is debugged, saving it does not run it in the backend.

Where it works: **local** projects (a Windows / macOS / Linux venv). A project **inside WSL**
cannot be debugged in place (the editor has no WSL debug transport). In a **Docker**
container the editor attaches to debugpy inside the container; the plugin's runner module
(`backend/_debug/u3k_cad_debug.py` and the `backend` folder of the installed plugin) has to
be mounted into the container and put on its `PYTHONPATH` in the compose file, and the
debug configuration started by hand (`"module": "u3k_cad_debug", "args": ["<script>"]`) —
*CAD: Debug Script* itself starts local sessions only. Without a shared folder the stops
still show the shapes (the answers come back through the debugger).

## The project's environment

The plugin's backend is a warm Python process started in the project's environment, so
your own CadQuery / build123d version, your jig modules and your packages are used, and a
script that hangs or crashes never touches the editor. It needs:

* Python **3.11 to 3.14** with **CadQuery** (2.8 or newer) **or build123d** (0.13 or
  newer) — and therefore OCP and numpy, which both bring. Without either library a run
  fails with a clear message.
* Optional: **jedi** for better console completion (else Python's `rlcompleter`).

The plugin brings its own copy of [ocp_tessellate](https://github.com/bernhard-42/ocp_tessellate)
(and its small pure-Python dependencies) for meshing; it is used only by the backend and
never shadows the packages of your project (`THIRD_PARTY_LICENSES.md`).

## Writing scripts

A script runs as `__main__` with `__file__` set, its own folder first on `sys.path` and the
project root as the working folder. Before every run, every module imported from inside the
project is forgotten, so changes to your own helper modules (jigs, part libraries) are
picked up without restarting anything. Installed packages are kept loaded (warm).

These functions are available without an import (CQ-editor compatible):

| Function | |
|---|---|
| `show_object(obj, name=None, options=None)` | show a Workplane, Shape, Assembly, Sketch, build123d object or builder, a list of them … `options`: `color` (a CSS name, `"#rrggbb"`, an RGB tuple of ints 0–255 or floats 0–1), `alpha` (**transparency**, 0 = opaque, as in CQ-editor), `rgba` (RGB + transparency), `edgecolor` / `edge_color`. Without a `name` the variable holding the object names it. The same explicit name again replaces the earlier object |
| `show(*objs, names=None, colors=None, alphas=None)` | ocp_vscode's `show` (here `alphas` are opacities, 1 = opaque); its viewer options are ignored |
| `debug(obj, name=None)` | show an object in red, semi-transparent, marked as debug |
| `log(*values)` | a line in the Log pane |
| `rand_color(alpha=0.0, cfloat=False)` | CQ-editor's random color (an options dict, or an RGBA tuple) |

`from ocp_vscode import show, show_object, set_port …` also works: while a script runs,
`ocp_vscode` is a stand-in whose `show`, `show_object` and `show_all` show in this preview
and whose other functions (`set_port`, `set_defaults`, `Camera` …) do nothing — scripts
written for VS Code's OCP CAD Viewer run unchanged.

Everything a script prints (stdout, stderr), its warnings and `log()` lines go to the Log
pane while it runs. An error shows the traceback lines inside your project only; the
objects of the last good run stay visible (greyed out) until the next run succeeds.

The **Variables** pane lists the script's variables (not its modules, functions and
classes); CAD objects can be opened in the **Inspector** (a CadQuery Workplane's stack with
each step's objects and workplane, a build123d builder's result, pending and last shapes,
a ShapeList's items). The **Console** runs Python in the namespace of the last run;
`show_object()` there adds to the preview.

## Picks, selector hints and measurements

A double click on a face, edge or vertex shows what it is (surface / curve type, centre,
normal or axis, radius, area / length, bounding box) and **selector hints**: selectors that
were evaluated by CadQuery / build123d on the shown object and select exactly the picked
element(s), e.g. `.faces(">Z")` or `.faces().sort_by(Axis.Z)[-1]`, plus the index form
(`.faces()[7]`) that always works but breaks when the model changes. Measurements are exact,
on the B-rep: the minimum distance between two picks (with its two points), the angle
between planar faces / straight edges / axes, the distance between centres, area, length,
volume and bounding box.

## Export

**STEP, STL, 3MF, BREP, glTF (`.glb` binary / `.gltf`), SVG and DXF** — all shown objects
or the selected ones, through the library's own exporters (CadQuery's `exporters` /
`Assembly.export`, build123d's `export_step`, `export_stl`, `Mesher`, `ExportSVG`,
`ExportDXF` …), so the files are what the library itself writes. Several objects go to STEP
and glTF as an assembly with their names and colors. SVG and DXF of 3D objects: CadQuery
projects an SVG and cuts a DXF section at the section height (default 0); build123d
projects both (visible and hidden lines) along the projection direction, or cuts a DXF
section when a section height is given. Options: tolerance and angular tolerance of the
meshes (STL, 3MF, glTF), binary STL / glTF, the SVG projection direction, the DXF section
height. A combination the library cannot write fails with its message.

## Commands

| Command | Id | Key |
|---|---|---|
| CAD: Run | `cad.run` | Ctrl+Alt+R (Python tabs) |
| CAD: Debug Script | `cad.debug` | |
| CAD: Cancel | `cad.cancel` | Ctrl+Alt+K (while a script runs or is debugged) |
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
| CAD: Toggle Parameters Pane | `cad.toggle_parameters` | |
| CAD: Write Parameters to Code | `cad.write_parameters` | |
| CAD: Reset Parameters | `cad.reset_parameters` | |

The main ones are in the **CAD** menu too. Bind others in your keymap, e.g.
`{"keys": ["ctrl+k", "5"], "command": "cad.view_iso"}`.

## Settings

In `settings.jsonc` under `"ocp_cad_preview": {…}` (or a project's `.untitled/project.json`
`"settings"`):

| Setting | Default | |
|---|---|---|
| `run_on_save` | `true` | run the script when its tab is saved (while its preview is open; only in a trusted folder) |
| `autoreload` | `true` | run it again when another program changes it on disk (while its preview is open) |
| `watch_imports` | `true` | with `autoreload`: also when a project module the last run imported changes |
| `run_timeout` | `120` | seconds before a run is stopped and the backend restarted (0: no limit) |
| `clear_before_run` | `true` | each run replaces the objects; `false` keeps earlier ones it does not show again (stale) |
| `preserve_properties` | `true` | keep the per-object mode / colour / alpha across runs |
| `fit_automatically` | `false` | fit the view after every run (else only the first) |
| `default_mode` | `"shaded"` | `"shaded"`, `"wireframe"` or `"transparent"` |
| `transparency` | `0.5` | opacity of transparent objects |
| `deviation` | `0.3` | tessellation: how far the mesh may stray from the surface, relative to the object's size (0.1: finer, ~4× the data) |
| `angular_tolerance` | `0.3` | tessellation: largest angle between facets (radians) |
| `projection` | `"ortho"` | `"ortho"` or `"perspective"` for a new preview |
| `control` | `"orbit"` | `"orbit"` (turntable) or `"trackball"` |
| `grid` | `false` | the XY grid in a new preview |
| `axes` | `false` | the axes in a new preview |
| `edge_color` | `"#707070"` | colour of the edges |
| `default_color` | `"#e8b024"` | colour of objects shown without one |
| `auto_open_panes` | `["objects", "log"]` | panes that open the first time a preview is ever shown (once) |
| `panes_follow_tab` | `true` | the CAD panes hide while a tab that is not a CAD script is active and come back with the next CAD script; `false`: they stay as you leave them |
| `export_stl_binary` | `true` | *CAD: Export…* writes binary STL (`false`: text STL) |

## Development

`backend/` runs in the project's Python (3.11+, linted as 3.11): `server.py` (the JSON-RPC
methods and their contract), `runner.py` (running scripts, no OCP), `tessellate.py`
(ocp_tessellate → three-cad-viewer data, picks back to the B-rep), `geometry.py` (OCP
geometry and measurements), `libs/` (CadQuery / build123d inspector and exports),
`hints*.py` (selector hints), `vendored.py` + `_vendor/` (the vendored packages),
`debughost.py` + `_debug/u3k_cad_debug.py` (inside a debugged program: the runner module
of *CAD: Debug Script* and the snapshots / calls the shim evaluates at a stop — their
protocol is the docstring of `debughost.py`).
`tools/bump_cad_viewer.py --check | --tcv X.Y.Z | --tessellate X.Y.Z` updates the vendored
three-cad-viewer / ocp_tessellate. Tests: `tests/ocp_cad_preview/` — the pure parts with the
repository's `uv run pytest`; `tests/ocp_cad_preview/real/` needs a Python with CadQuery or
build123d (`<venv>/python -m pytest tests/ocp_cad_preview`; CI jobs "CAD backend").

The plugin has three parts: the **shim** (`main.py` + the pure modules `model.py`,
`scripts.py`, `settings.py`, `exports.py`, `debugging.py`, `panes.py`; standard library and
`untitled3000.api` only),
the **backend** (`backend/`, run in the project's environment; its protocol is the docstring
of `backend/server.py`) and the **pages** (`web/`).

- `web/viewer.html` / `viewer.js` — the 3D preview; `web/tcv_adapter.js` is the only module
  that talks to three-cad-viewer (vendored, exact version and integrity in
  `web/vendor/three-cad-viewer/VERSION.json`), `web/viewer_logic.js` the pure helpers (paths,
  picks, display plans, exact measurements) tested under node.
- `web/objects|inspector|variables|console|log|parameters.html` — the panes (each gets
  messages only while it is visible, and a snapshot when it is shown); `params.py` finds
  the parameters (`ast`) and replaces their literals in the text a run gets.

Messages between the shim and the 3D page (`kind`):

| Shim → page | Page → shim |
|---|---|
| `config {config}` · `model {run, model, styles, override, removed, fit}` · `styles {styles, override, removed}` · `status {state, summary, has_model}` · `not_cad {on, message}` · `action {action}` · `highlight {paths}` · `overlay {model}` · `pick_info {picks, info \| error \| pending}` · `measure_result {tool, seq, picks, center, result \| error}` · `screenshot {id, name}` | `hello {webgl2, version, error}` · `rendered {run, ok, error}` · `pick {path, component, object, point}` · `selection {picks}` · `measure {tool, seq, picks, center}` · `insert {code}` · `copied {code}` · `screenshot {id, error}` (the PNG itself: `u3k.postBlob(name, bytes)`) · `run` · `cancel` |

Paths in messages are the backend's (`/plate`, `/plate/faces/faces_6`); the page maps them to
the viewer's tree under the model's root group. Each pane sends `hello` when it loads and gets
a full snapshot. Tests: `tests/ocp_cad_preview/` (pure modules, the shim against API fakes,
the page's logic under node) and `editor_tests/test_ocp_cad_preview_in_editor.py` (the real
editor and web view: three-cad-viewer under the editor's CSP, WebGL 2, a recorded model,
picks, diagnostics in the Problems pane, the content condition, autoreload on another
program's write, a screenshot blob; with `U3K_TEST_CAD_PYTHON=<a Python with CadQuery>` also
the real backend end to end and a *CAD: Debug Script* stop under debugpy), run on CI.
`status` states: `running`, `ok`, `paused` (stopped in the debugger), `error`,
`cancelled`; `objects` rows carry `debug` and `local` (a local of the stopped frame).
