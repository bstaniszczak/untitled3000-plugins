# Changelog — OCP CAD Preview (`ocp_cad_preview`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `ocp_cad_preview/vX.Y.Z`.

## [Unreleased]

### Added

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
- Export to STEP, STL, 3MF, BREP, glTF, SVG, DXF and PNG screenshots (a small save dialog).
- Commands `cad.*`, the *CAD* menu and the settings `ocp_cad_preview.*`.
