# Changelog — OCP CAD Preview (`ocp_cad_preview`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `ocp_cad_preview/vX.Y.Z`.

## [Unreleased]

## [0.3.0] - 2026-12-02

### Security
- The plugin no longer runs a script on its own unless the editor trusts its folder
  (`ctx.is_trusted`, Untitled 3000 0.6.0); an older editor has no trust, so nothing runs on
  its own there (*CAD: Run* and *CAD: Debug Script* still run the file, explicitly). Before, a `.py` file opened from outside a trusted project was executed
  by the first preview, by run on save and by autoreload. The pane now says "Not run: the
  file is outside a trusted folder"; *CAD: Run* still runs it once. `cad.show_preview`
  documents that the preview runs the script.

## [0.2.0] - 2026-12-01

0.2.0 needs Untitled 3000 0.5.0 (plugin API 1.3).

### Added

- *CAD: Debug Script* (`cad.debug`): the script runs under the editor's debugger (debugpy,
  with the project's Python) through the plugin's runner module; at every stop the 3D
  preview shows the objects shown so far plus the CAD objects among the stopped frame's
  locals (tessellated in the debugged program, marked *debug: local* in CAD Objects), CAD
  Variables lists the frame's locals (CAD ones selectable / inspectable), picks,
  measurements, the inspector and the console work on the stop; after the session the
  objects of the whole run stay. Breakpoints and stepping are the editor's Debug UI;
  *CAD: Cancel* ends the session.
- Autoreload: the script runs again when another program changes it or a module of the
  project that the last run imported (settings `autoreload`, `watch_imports`, both on).
  The backend's run result reports those modules (`imports`).
- The CAD Parameters pane (`cad.toggle_parameters`): the script's literal module-level
  constants; a changed value runs the script with it without editing the file,
  *CAD: Write Parameters to Code* (`cad.write_parameters`) puts the values into the script
  in one undo step, *CAD: Reset Parameters* (`cad.reset_parameters`) forgets them.
- Settings `autoreload`, `watch_imports`, `export_stl_binary`.
- The CAD panes follow the active tab (`ocp_cad_preview.panes_follow_tab`, on by default):
  a tab that is not a CadQuery / build123d script hides the shown ones (also those stacked
  behind another pane), the next CAD script shows exactly those again — remembered per
  project, so also after a restart; a pane hidden or shown by hand stays so until the next
  switch between a CAD script and another tab. `CAD: …` commands on Python that is not a
  CAD script say so and run nothing.

### Changed

- Run errors are diagnostics (`cad`): a squiggle, the gutter dot, the hover, F8 and the
  editor's Problems pane, in the script and in the project module that raised; the
  backend's paths (WSL, Docker) are mapped to the editor's and back (`Backend.local_path`
  / `remote_path`) instead of the file-name fallback; the annotation below the line is
  gone.
- The 3D preview applies only to Python files that import cadquery / build123d (a content
  condition): *View: Toggle Preview* on other Python files says there is no preview.
- *CAD: Export…* and *CAD: Save Screenshot…* use the system's save dialog (the file type
  chooses the export format; the folder and the format used last are remembered per
  project); the web save dialog is gone. Screenshots come from the page as a blob, so a
  large view is no longer limited to 4 MB.
- The panes of `auto_open_panes` open by themselves once ever, not once per editor
  session; the panes get data only while they are visible and a fresh snapshot when they
  are shown again.

## [0.1.0] - 2026-12-01

Needs Untitled 3000 0.4.0 (plugin API 1.2). Known limitation: the preview toggle and the CAD
panes also show on Python tabs that are not CAD scripts (limited to CAD scripts in 0.2.0).

### Added

- The backend (in the project's Python 3.11–3.14 with CadQuery or build123d): runs a script
  as `__main__` with CQ-editor's `show_object` (options `color`, `alpha`, `rgba`,
  `edgecolor`), `debug`, `log`, `rand_color` and ocp_vscode's `show` (also through
  `import ocp_vscode`); reloads the project's own modules before every run; streams
  stdout, stderr, warnings and `log()` to the Log pane; reports errors with the frames of
  the project only and keeps the previous objects on an error.
- Tessellation for three-cad-viewer with a vendored ocp_tessellate 3.7.0; picks map back
  to the exact B-rep face / edge / vertex: geometry info, verified selector hints and the
  index form, exact measurements (distance with points, angle, centre distance, area,
  length, volume, bounding box).
- Inspector data for a CadQuery Workplane's stack, build123d builders and ShapeLists;
  variables; a console with completion (jedi when installed).
- Export to STEP, STL, 3MF, BREP, glTF, SVG and DXF through CadQuery's / build123d's own
  exporters.
- Vendored three-cad-viewer 5.2.1 and `tools/bump_cad_viewer.py` to update it and
  ocp_tessellate (checksums checked); `THIRD_PARTY_LICENSES.md`.
- The 3D preview of a CadQuery / build123d tab (a side-by-side preview, *CAD: Show 3D
  Preview*): three-cad-viewer 5.2.1 (vendored) with its toolbar — views, orthographic /
  perspective, grid, axes, section planes, measure and select tools; the theme follows the
  editor's, the camera stays across runs and restarts.
- Runs on save and with *CAD: Run* (Ctrl+Alt+R) in the project's Python environment;
  *CAD: Cancel* (Ctrl+Alt+K) and a run timeout restart the backend. An error keeps the
  model greyed out, marks the line in the script and lists the frames in Problems; a Python
  file without cadquery / build123d imports is not run.
- Picking as three-cad-viewer does it: a click in its tree selects an object (its
  `show_object` line), a double click identifies a face / edge with verified selector hints
  (Copy, Insert at caret) and the fragile index form; exact measurements replace the mesh
  values.
- Panes: CAD Objects (modes, colour, alpha, only, clear, export), CAD Inspector, CAD
  Variables, CAD Console, CAD Log (+ Problems); each can be shown / hidden.
- The export and screenshot (PNG) dialog: format, file next to the script by default.
- Commands `cad.*`, the *CAD* menu and the settings `ocp_cad_preview.*`.

[0.3.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/ocp_cad_preview/v0.3.0
[0.2.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/ocp_cad_preview/v0.2.0
[0.1.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/ocp_cad_preview/v0.1.0
