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
