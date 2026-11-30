"""OCP CAD Preview: a live 3D preview for CadQuery and build123d scripts (plugin API 1.2).

This part runs inside the editor and imports only the standard library and
``untitled3000.api``. Every script run, tessellation, pick, measurement and export happens
in the plugin's **backend** (``backend/server.py``), a warm process in the *project's*
Python environment — so the project's own CadQuery / build123d and its jig modules are used,
and a script that hangs or crashes never touches the editor.

Surfaces (each one can be shown / hidden):

* the **3D preview** of a Python tab — a preview provider (``side``, ``toggle``: Edit /
  Preview or side by side, like Markdown) with three-cad-viewer (``web/viewer.html``,
  vendored, exact version pin);
* panes (web panes, dockable, in the *View* menu): **Objects**, **Inspector**,
  **Variables**, **Console**, **Log** (+ Problems);
* commands ``cad.*`` (run, the viewer's views and modes, export, screenshot, show / hide of
  each pane) and settings ``ocp_cad_preview.*``.

Picking follows three-cad-viewer's own model: a click selects an object (tree + its
``show_object`` line), a double click identifies a face / edge (info + verified selector
hints), the Select tool collects several.
"""

from __future__ import annotations

from untitled3000 import api

NAME = "ocp_cad_preview"


def activate(ctx: api.PluginContext) -> None:
    """Register the preview provider, panes and commands (filled in by the 0.1.0 work)."""
