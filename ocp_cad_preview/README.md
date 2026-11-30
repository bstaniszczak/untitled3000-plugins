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

## Development

`backend/` runs in the project's Python (3.11+, linted as 3.11): `server.py` (the JSON-RPC
methods and their contract), `runner.py` (running scripts, no OCP), `tessellate.py`
(ocp_tessellate → three-cad-viewer data, picks back to the B-rep), `geometry.py` (OCP
geometry and measurements), `libs/` (CadQuery / build123d inspector and exports),
`hints*.py` (selector hints), `vendored.py` + `_vendor/` (the vendored packages).
`tools/bump_cad_viewer.py --check | --tcv X.Y.Z | --tessellate X.Y.Z` updates the vendored
three-cad-viewer / ocp_tessellate. Tests: `tests/ocp_cad_preview/` — the pure parts with the
repository's `uv run pytest`; `tests/ocp_cad_preview/real/` needs a Python with CadQuery or
build123d (`<venv>/python -m pytest tests/ocp_cad_preview`; CI jobs "CAD backend").
