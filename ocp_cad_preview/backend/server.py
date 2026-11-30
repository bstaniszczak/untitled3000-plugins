"""The OCP CAD preview's backend: a warm process in the **project's** Python environment
(plugin API 1.2 backends, ``env="project"``; locally, in WSL or in the project's Docker
container). It runs CadQuery / build123d scripts, keeps the shown objects of the last run,
tessellates them for the viewer and answers questions about them (picks, selector hints,
exact measurements, the workplane stack, the console).

Python: the project's (3.11 or newer — the OCP wheels exist for 3.11 to 3.14); this package
imports only the standard library, its own modules, the **vendored** ``ocp_tessellate``
(``backend/_vendor/``) and what the project's environment has (OCP, numpy, cadquery and / or
build123d). Nothing is ever installed into the project.

Protocol — JSON-RPC methods (params → result). Positions are 1-based lines as in
tracebacks; paths are absolute paths of the backend's machine (the shim maps them). Every
object of a run has a **tree path** ``/<name>`` (``/<name>/<part>`` for assembly parts) — the
same path three-cad-viewer uses, so a pick (``path`` + ``component``) maps straight back.

* ``run`` ``{file, text, root, settings}`` → ``RunResult``. Runs ``text`` as the module
  ``__main__`` with ``__file__ = file``, ``sys.path[0]`` = the script's folder, the working
  folder ``root``. Before the run every module loaded from inside ``root`` is purged
  (jig libraries are re-imported), the injected names are ``show_object``, ``show``,
  ``debug``, ``log``, ``rand_color`` (CQ-editor / ocp_vscode compatible). ``settings``:
  ``{deviation, angular_tolerance, edge_color, default_color, default_alpha,
  transparency}``. Progress notifications while it runs: ``{"log": LogLine}``.
  ``RunResult`` = ``{run, status: "ok" | "error", library: "cadquery" | "build123d" |
  "mixed" | null, model, objects: [ObjectInfo], variables: [VarInfo], error: ErrorInfo |
  null, log: [LogLine], duration_ms}``. ``model`` is the three-cad-viewer ``shapes`` data
  of the shown objects (null when nothing is shown); on an error the previous run's
  objects stay (the shim greys them out).
* ``pick`` ``{run, picks: [{path, component}]}`` → ``PickInfo`` — one or more picked
  faces / edges / vertices (``component`` as three-cad-viewer reports it, e.g.
  ``"/base/faces/faces_7"``): ``{items: [{path, kind, index, geom_type, center, normal |
  axis | null, size (area / length), bbox}], hints: [Hint], index_form}``. ``Hint`` =
  ``{code, library, count}`` — only **verified** selectors (evaluated on the shown object,
  the result is exactly the picked set, ``IsSame``), simplest first; ``index_form`` = the
  index expression (always given, labelled "fragile" by the UI).
* ``measure`` ``{run, picks: [{path, component}]}`` (1 or 2 picks) → ``{distance,
  min_points, angle_deg, center_distance, area, length, volume, bbox}`` — exact, on the
  B-rep (BRepExtrema / GProp); keys that do not apply are null.
* ``inspect`` ``{run, variable}`` → ``{frames: [{label, plane, objects: [{type, value,
  path}]}], model}`` — a CadQuery Workplane's stack (``parent`` chain, ``objects``, the
  plane) or a build123d ShapeList / builder; ``model`` = the frame objects as extra
  three-cad-viewer shapes for highlighting (paths under ``/__inspect__``).
* ``export`` ``{run, paths, format, file, options}`` → ``{file}`` — ``format`` one of
  ``step``, ``stl``, ``3mf``, ``brep``, ``gltf``, ``svg``, ``dxf`` through the library's own
  exporters (``options``: ``tolerance``, ``angular_tolerance``, ``binary``,
  ``projection_dir``, ``section_height``).
* ``console`` ``{source}`` → ``{output, more, changed}`` — one line / block in the
  namespace of the last run (``code.InteractiveConsole`` semantics: ``more`` = needs more
  input); ``changed`` = ``show_object`` was called, the shim re-reads ``objects``.
* ``complete`` ``{source, cursor}`` → ``{items: [str]}`` — console completion (jedi when the
  environment has it, else ``rlcompleter``).
* ``objects`` ``{run}`` → ``{model, objects}`` — the current shown objects (after the
  console changed them).

Records: ``ObjectInfo`` = ``{path, name, parent, kind (the Python type, e.g.
"cadquery.Workplane"), file, line (of the show_object / show call), color, alpha,
edge_color, debug (shown by debug()), children: [path]}``; ``VarInfo`` = ``{name, type,
value (a short repr), cad (a CAD object: inspectable / showable)}``; ``ErrorInfo`` =
``{type, message, frames: [{file, line, name, text}]}`` (frames inside the project or the
script only, innermost last); ``LogLine`` = ``{time, level ("info" | "warning" | "error" |
"stdout" | "stderr"), message}``.

A script that never ends is stopped by the shim (``cancel_all`` + backend restart); the
warm state is lost then, the next ``run`` starts fresh.
"""

from __future__ import annotations

from typing import Any

METHODS = ("run", "pick", "measure", "inspect", "export", "console", "complete", "objects")

# error codes of our own (BackendError.code in the editor)
NO_RUN = 2001  # "run" is unknown or was replaced by a newer one
BAD_REQUEST = 2002
NO_LIBRARY = 2003  # neither cadquery nor build123d importable in the project's environment
EXPORT_FAILED = 2004


class Handlers:
    """The request handlers (tests call them directly)."""

    def __init__(self, server: Any) -> None:
        self.server = server

    def run(self, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def pick(self, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def measure(self, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def inspect(self, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def export(self, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def console(self, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def complete(self, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def objects(self, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError


def setup(server: Any) -> Handlers:
    handlers = Handlers(server)
    for name in METHODS:
        server.method(name)(getattr(handlers, name))
    return handlers
