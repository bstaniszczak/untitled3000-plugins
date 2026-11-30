# Changelog — OCP CAD Preview (`ocp_cad_preview`)

All notable changes to this plugin are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the plugin uses
[Semantic Versioning](https://semver.org/). Releases are tagged `ocp_cad_preview/vX.Y.Z`.

## [Unreleased]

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
