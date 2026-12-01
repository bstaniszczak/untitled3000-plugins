# Changelog — OCP CAD Preview (`ocp_cad_preview`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `ocp_cad_preview/vX.Y.Z`.

## [Unreleased]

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

[0.1.0]: https://github.com/mstaniszczak/untitled3000-plugins/releases/tag/ocp_cad_preview/v0.1.0
