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
object of a run has a **tree path** ``/Group/<name>`` (``/Group/<name>/<part>`` for
assembly parts; ``Group`` is the root node three-cad-viewer's tree needs) — the same path
three-cad-viewer uses, so a pick (``path`` + ``component``) maps straight back.

* ``run`` ``{file, text, root, settings}`` → ``RunResult``. Runs ``text`` as the module
  ``__main__`` with ``__file__ = file``, ``sys.path[0]`` = the script's folder, the working
  folder ``root``. Before the run every module loaded from inside ``root`` is purged
  (jig libraries are re-imported), the injected names are ``show_object``, ``show``,
  ``debug``, ``log``, ``rand_color`` (CQ-editor / ocp_vscode compatible; ``import
  ocp_vscode`` gets the same functions). ``settings``:
  ``{deviation, angular_tolerance, edge_color, default_color, default_alpha,
  transparency}``. Progress notifications while it runs: ``{"log": LogLine}``.
  ``RunResult`` = ``{run, status: "ok" | "error", library: "cadquery" | "build123d" |
  "mixed" | null, model, objects: [ObjectInfo], variables: [VarInfo], error: ErrorInfo |
  null, log: [LogLine], duration_ms, timings: {exec_ms, tessellate_ms}, imports: [path]}``
  (``imports``: the files of the project's own modules the script imported — the shim
  watches them to run again when one changes on disk). ``model`` is
  the three-cad-viewer ``shapes`` data of the shown objects (the instanced format
  ``{instances, shapes}``; null when nothing is shown); on an error ``model`` is null and
  ``objects`` are the previous run's, which stay (the shim greys them out; picks and
  measurements keep working on them with the new ``run``).
* ``pick`` ``{run, picks: [{path, component}]}`` → ``PickInfo`` — one or more picked
  faces / edges / vertices (``component`` as three-cad-viewer reports it, e.g.
  ``"/Group/base/faces/faces_7"``; a component that is an object's path picks the
  object): ``{items: [{path, kind, index, geom_type, center, normal, axis, radius, size
  (area / length / volume), bbox}], hints: [Hint], index_form}`` (``normal`` / ``axis``
  ``{origin, direction}`` / ``radius`` null where they do not apply). ``Hint`` =
  ``{code, library, count}`` — only **verified** selectors (evaluated on the shown object,
  the result is exactly the picked set, ``IsSame``), simplest first; ``index_form`` = the
  index expression (always given for faces / edges / vertices, labelled "fragile" by the
  UI).
* ``measure`` ``{run, picks: [{path, component}]}`` (1 or 2 picks) → ``{distance,
  min_points, angle_deg, center_distance, area, length, volume, bbox}`` — exact, on the
  B-rep (BRepExtrema / GProp); keys that do not apply are null.
* ``inspect`` ``{run, variable}`` → ``{frames: [{label, plane, objects: [{type, value,
  path}]}], model}`` — a CadQuery Workplane's stack (``parent`` chain, ``objects``, the
  plane) or a build123d ShapeList / builder; ``model`` = the frame objects as extra
  three-cad-viewer shapes for highlighting (paths under ``/__inspect__``; ``pick`` and
  ``measure`` accept them too).
* ``export`` ``{run, paths, format, file, options}`` → ``{file}`` — ``format`` one of
  ``step``, ``stl``, ``3mf``, ``brep``, ``gltf``, ``svg``, ``dxf`` through the library's own
  exporters (``options``: ``tolerance``, ``angular_tolerance``, ``binary``,
  ``projection_dir``, ``section_height``); ``paths`` empty / null = every shown object.
* ``console`` ``{source}`` → ``{output, more, changed}`` — one line / block in the
  namespace of the last run (``code.InteractiveConsole`` semantics: ``more`` = needs more
  input); ``changed`` = ``show_object`` was called, the shim re-reads ``objects``.
* ``complete`` ``{source, cursor}`` → ``{items: [str]}`` — console completion (jedi when the
  environment has it, else ``rlcompleter``); each item replaces the identifier part after
  the last dot before ``cursor``.
* ``objects`` ``{run}`` → ``{model, objects}`` — the current shown objects (after the
  console changed them).

Records: ``ObjectInfo`` = ``{path, name, parent, kind (the Python type, e.g.
"cadquery.Workplane"; for parts "group" or the drawn kind), file, line (of the show_object
/ show call), color, alpha (opacity), edge_color, debug (shown by debug(), or a local of
a stopped frame), local (a local of a stopped frame: the debugger's snapshot,
``backend/debughost.py``), children: [path]}``; ``VarInfo`` = ``{name, type, value (a short
repr), cad (a CAD object: inspectable / showable)}``; ``ErrorInfo`` = ``{type, message,
frames: [{file, line, name, text}]}`` (frames inside the project or the script only,
innermost last); ``LogLine`` =
``{time, level ("info" | "warning" | "error" | "stdout" | "stderr"), message}``.

A script that never ends is stopped by the shim (``cancel_all`` + backend restart); the
warm state is lost then, the next ``run`` starts fresh.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import threading
import time
from typing import Any

from .runner import Runner, Shown, detect_library, variables

METHODS = ("run", "pick", "measure", "inspect", "export", "console", "complete", "objects")

# error codes of our own (BackendError.code in the editor)
NO_RUN = 2001  # "run" is unknown or was replaced by a newer one
BAD_REQUEST = 2002
NO_LIBRARY = 2003  # neither cadquery nor build123d importable in the project's environment
EXPORT_FAILED = 2004

FORMATS = ("step", "stl", "3mf", "brep", "gltf", "svg", "dxf")
_SUBS = {"face": "faces", "edge": "edges", "vertex": "vertices"}


def library_available() -> list[str]:
    """The CAD libraries the environment has (importable, not imported)."""
    return [name for name in ("cadquery", "build123d") if importlib.util.find_spec(name)]


def _hints_module() -> Any:
    """``backend/hints.py`` (verified selector hints), None when it is not there."""
    try:
        return importlib.import_module(f"{__package__}.hints")
    except ImportError:
        return None


def simple_index_form(library: str | None, kind: str, indices: list[int]) -> str:
    """``.faces().vals()[7]`` (CadQuery) / ``.faces()[7]`` (build123d); several joined."""
    method = _SUBS.get(kind)
    if method is None:
        return ""
    base = f".{method}().vals()" if library == "cadquery" else f".{method}()"
    return ", ".join(f"{base}[{i}]" for i in indices)


class Handlers:
    """The request handlers (tests call them directly)."""

    def __init__(self, server: Any) -> None:
        self.server = server
        self.lock = threading.RLock()
        self.runner = Runner()
        self.run_id = 0
        self.settings: dict[str, Any] = {}
        self.model: Any = None  # tessellate.Model of the shown objects
        self.inspect_model: Any = None
        self._built_from: tuple[int, int] = (0, 0)  # (id(registry), calls) of self.model
        self.libraries: list[str] | None = None
        self.warm_hints = True  # describe the shown objects for hints after a run

    def _error(self, code: int, message: str) -> Exception:
        return self.server.Error(code, message)

    def _progress_log(self, line: dict[str, Any]) -> None:
        self.server.progress({"log": line})

    def _require_library(self) -> None:
        if self.libraries is None:
            self.libraries = library_available()
        if not self.libraries:
            raise self._error(
                NO_LIBRARY,
                "neither cadquery nor build123d can be imported in the project's Python",
            )

    def _check_run(self, params: dict[str, Any]) -> Any:
        if params.get("run") != self.run_id or self.run_id == 0:
            raise self._error(NO_RUN, f"run {params.get('run')!r} is not the current run")
        if self.model is None:
            raise self._error(NO_RUN, "nothing is shown")
        return self.model

    def _build(self, items: list[Shown], log_lines: list[dict[str, Any]], sink: Any) -> Any:
        from . import tessellate

        with self.runner.logging_to(sink, log_lines):
            return tessellate.build(items, self.settings, log=self.runner.emit)

    # -- methods ------------------------------------------------------------------------
    def run(self, params: dict[str, Any]) -> dict[str, Any]:
        text = params.get("text")
        file = str(params.get("file") or "")
        root = str(params.get("root") or (os.path.dirname(file) if file else ""))
        if not isinstance(text, str):
            raise self._error(BAD_REQUEST, "text must be a string")
        settings = params.get("settings") or {}
        if not isinstance(settings, dict):
            raise self._error(BAD_REQUEST, "settings must be an object")
        self._require_library()
        from . import tessellate

        with self.lock:
            start = time.perf_counter()
            self.run_id += 1
            self.settings = dict(settings)
            self.inspect_model = None
            hints_mod = _hints_module()
            if hints_mod is not None:
                hints_mod.clear_cache()
            outcome = self.runner.run(file, text, root, sink=self._progress_log)
            error, model_data, tess_ms = outcome.error, None, 0.0
            if outcome.status == "ok":
                t = time.perf_counter()
                try:
                    model = self._build(outcome.registry.items, outcome.log, self._progress_log)
                except Exception as e:  # the tessellation itself failed
                    error = {"type": type(e).__name__, "message": str(e), "frames": []}
                    self.runner.emit_to(
                        outcome.log, self._progress_log, "error", f"tessellation failed: {e}"
                    )
                else:
                    self.model = model
                    self._built_from = (id(outcome.registry), outcome.registry.calls)
                    model_data = model.data
                    self._warm_hints(self.run_id)  # starts after this request returns
                tess_ms = (time.perf_counter() - t) * 1000
            objects = tessellate.object_infos(self.model) if self.model is not None else []
            return {
                "run": self.run_id,
                "status": "error" if error else "ok",
                "library": detect_library(outcome.namespace, outcome.registry.items),
                "model": model_data,
                "objects": objects,
                "variables": variables(outcome.namespace),
                "error": error,
                "log": outcome.log,
                "duration_ms": round((time.perf_counter() - start) * 1000, 1),
                "timings": {
                    "exec_ms": round(outcome.exec_ms, 1),
                    "tessellate_ms": round(tess_ms, 1),
                },
                "imports": outcome.imports,
            }

    def _resolve(self, model: Any, pick: Any) -> Any:
        from . import tessellate

        if not isinstance(pick, dict):
            raise self._error(BAD_REQUEST, "a pick must be {path, component}")
        component = str(pick.get("component") or pick.get("path") or "")
        target = model
        if component.startswith(f"/{tessellate.INSPECT_ROOT}/") and self.inspect_model is not None:
            target = self.inspect_model
        try:
            return target, tessellate.resolve(target, pick)
        except LookupError as e:
            raise self._error(BAD_REQUEST, str(e)) from None

    def _picks(self, params: dict[str, Any], most: int | None = None) -> list[tuple[Any, Any]]:
        picks = params.get("picks")
        if not isinstance(picks, list) or not picks or (most and len(picks) > most):
            n = f"1 to {most}" if most else "one or more"
            raise self._error(BAD_REQUEST, f"picks must be a list of {n} picks")
        model = self._check_run(params)
        return [self._resolve(model, p) for p in picks]

    def pick(self, params: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            resolved = self._picks(params)
            from . import geometry  # OCP: only with a run

            items = []
            for _model, r in resolved:
                info = geometry.describe(r.shape)
                items.append(
                    {
                        "path": r.path,
                        "kind": r.kind if r.kind != "object" else info["kind"],
                        "index": r.index,
                        "geom_type": info["geom_type"],
                        "center": info["center"],
                        "normal": info["normal"],
                        "axis": info["axis"],
                        "radius": info["radius"],
                        "size": info["size"],
                        "bbox": info["bbox"],
                    }
                )
            hints, index_form = self._hints(resolved)
            return {"items": items, "hints": hints, "index_form": index_form}

    def _hint_target(self, model: Any, picked: Any) -> tuple[Any, str | None]:
        """The object selectors are evaluated on for a pick on ``picked.leaf``: the shown
        object itself, or for an assembly part the part's own Workplane / Shape (its moved
        copies match by ``IsPartner``); None when there is none (a container's item)."""
        from . import libs, tessellate

        shown = tessellate.shown_object(model, picked.path)
        library = tessellate.library_of_shown(shown)
        leaf = picked.leaf
        if shown is None or library is None or leaf is None:
            return None, library
        obj, kind = shown.obj, libs.kind(shown.obj)
        if leaf.id == leaf.top:
            if kind == "sketch":  # a CadQuery Sketch: its faces
                return getattr(obj, "_faces", None), library
            return (obj, library) if kind != "list" else (None, library)
        name = leaf.id.rsplit("/", 1)[-1]
        if kind == "assembly":
            part = getattr(obj, "objects", {}).get(name)
            inner = getattr(part, "obj", None)
            return (inner if libs.is_cad(inner) else None), library
        if library == "build123d":
            todo = list(getattr(obj, "children", None) or [])
            while todo:
                child = todo.pop(0)
                if getattr(child, "label", None) == name:
                    return child, library
                todo.extend(getattr(child, "children", None) or [])
        return None, library

    def _hints(self, resolved: list[tuple[Any, Any]]) -> tuple[list[dict[str, Any]], str]:
        kinds = {r.kind for _, r in resolved}
        leaves = {r.leaf.id if r.leaf else None for _, r in resolved}
        if len(kinds) != 1 or len(leaves) != 1 or None in leaves:
            return [], ""
        kind = kinds.pop()
        if kind not in _SUBS:
            return [], ""
        model, first = resolved[0]
        obj, library = self._hint_target(model, first)
        # the viewer's numbers: the fallback when the hints module cannot place them
        form = simple_index_form(library, kind, [r.index for _, r in resolved])
        hints_mod = _hints_module()
        if hints_mod is None or obj is None or library is None:
            return [], form
        shapes = [r.shape for _, r in resolved]
        hints: list[dict[str, Any]] = []
        try:
            hints = list(hints_mod.selector_hints(obj, library, kind, shapes))
            positions = hints_mod.element_indices(obj, library, kind, shapes)
            if None not in positions:
                form = str(hints_mod.index_form(obj, library, kind, positions)) or form
        except Exception as e:
            self.server.log(f"selector hints failed: {type(e).__name__}: {e}")
        return hints, form

    def _warm_hints(self, run_id: int) -> None:
        """Describe the shown objects for the hints in the background after a run (the
        first pick on a big model is faster then); stops when a newer run starts."""
        from . import tessellate

        hints_mod = _hints_module()
        if hints_mod is None or not self.warm_hints or self.model is None:
            return
        targets = []
        for path, shown in self.model.tops.items():
            leaf = self.model.leaves.get(path)
            library = tessellate.library_of_shown(shown)
            if leaf is not None and library:
                obj, _ = self._hint_target(
                    self.model, tessellate.Picked(path, "object", None, None, leaf)
                )
                if obj is not None:
                    targets.append((obj, library))

        def work() -> None:
            for obj, library in targets:
                for kind in ("face", "edge", "vertex"):
                    with self.lock:
                        if self.run_id != run_id:
                            return
                        try:
                            hints_mod.warm(obj, library, (kind,))
                        except Exception:
                            return

        if targets:
            threading.Thread(target=work, name="cad-hints-warm", daemon=True).start()

    def measure(self, params: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            resolved = self._picks(params, most=2)
            from . import geometry  # OCP: only with a run

            return geometry.measure([r.shape for _, r in resolved])

    def inspect(self, params: dict[str, Any]) -> dict[str, Any]:
        from . import libs, tessellate

        name = str(params.get("variable") or "")
        with self.lock:
            if self.run_id == 0 or (
                params.get("run") is not None and params.get("run") != self.run_id
            ):
                raise self._error(NO_RUN, f"run {params.get('run')!r} is not the current run")
            ns = self.runner.namespace
            if name in ns:
                value = ns[name]
            else:
                try:
                    value = eval(name, ns)  # an expression of the console's namespace
                except Exception as e:
                    raise self._error(BAD_REQUEST, f"no variable {name!r}: {e}") from None
            first = value[0] if isinstance(value, (list, tuple)) and value else value
            lib = libs.library_of(value) or libs.library_of(first)
            if lib == "build123d":
                from .libs import build123d as mod
            else:
                from .libs import cadquery as mod
            if lib is None and not libs.is_cad(value):
                raise self._error(BAD_REQUEST, f"{name!r} is not a CAD object")
            try:
                raw = mod.frames(value)
            except Exception as e:
                raise self._error(
                    BAD_REQUEST, f"cannot inspect {name!r}: {type(e).__name__}: {e}"
                ) from None
            shown: list[Shown] = []
            for fi, frame in enumerate(raw):
                for oi, item in enumerate(frame["items"]):
                    if libs.is_cad(item["obj"]):
                        shown.append(Shown(item["obj"], f"{fi}_{oi}"))
            lines: list[dict[str, Any]] = []
            model = None
            if shown:
                with self.runner.logging_to(None, lines):
                    model = tessellate.build(shown, self.settings, root=tessellate.INSPECT_ROOT)
            self.inspect_model = model
            tops = model.tops if model is not None else {}
            frames = []
            for fi, frame in enumerate(raw):
                objects = []
                for oi, item in enumerate(frame["items"]):
                    path = f"/{tessellate.INSPECT_ROOT}/{fi}_{oi}"
                    objects.append(
                        {
                            "type": item["type"],
                            "value": item["value"],
                            "path": path if path in tops else None,
                        }
                    )
                frames.append(
                    {"label": frame["label"], "plane": frame["plane"], "objects": objects}
                )
            return {"frames": frames, "model": model.data if model is not None else None}

    def export(self, params: dict[str, Any]) -> dict[str, Any]:
        from . import libs, tessellate

        fmt = str(params.get("format") or "").lower()
        file = str(params.get("file") or "")
        options = params.get("options") or {}
        if fmt not in FORMATS:
            raise self._error(BAD_REQUEST, f"unknown format {fmt!r} (one of {', '.join(FORMATS)})")
        if not file:
            raise self._error(BAD_REQUEST, "no file")
        with self.lock:
            model = self._check_run(params)
            paths = params.get("paths") or list(model.tops)
            infos = {o["path"]: o for o in tessellate.object_infos(model)}
            libraries = [
                tessellate.library_of_shown(tessellate.shown_object(model, p)) for p in paths
            ]
            library = next((lib for lib in libraries if lib), None)
            if library is None:
                library = (self.libraries or library_available() or ["cadquery"])[0]
            if library == "build123d":
                from .libs import build123d as mod
            else:
                from .libs import cadquery as mod
            entries = []
            for path, lib in zip(paths, libraries, strict=True):
                info = infos.get(path)
                if info is None:
                    raise self._error(BAD_REQUEST, f"no object {path!r}")
                shown = model.tops.get(path)
                if shown is not None and lib == library and libs.is_cad(shown.obj):
                    obj = shown.obj
                else:  # a part, or an object of the other library: its B-rep
                    _, picked = self._resolve(model, {"component": path})
                    obj = mod.wrap(picked.shape)
                entries.append((info["name"], obj, _rgba(info)))
            folder = os.path.dirname(os.path.abspath(file))
            if not os.path.isdir(folder):
                raise self._error(EXPORT_FAILED, f"the folder {folder} does not exist")
            try:
                with self.runner.logging_to(None, []):
                    mod.export(entries, fmt, file, dict(options))
            except Exception as e:
                raise self._error(
                    EXPORT_FAILED,
                    f"{fmt.upper()} export with {library} failed: {type(e).__name__}: {e}",
                ) from None
            return {"file": file}

    def console(self, params: dict[str, Any]) -> dict[str, Any]:
        source = params.get("source")
        if not isinstance(source, str):
            raise self._error(BAD_REQUEST, "source must be a string")
        with self.lock:
            return self.runner.console(source)

    def complete(self, params: dict[str, Any]) -> dict[str, Any]:
        source = str(params.get("source") or "")
        cursor = params.get("cursor")
        with self.lock:
            return {
                "items": self.runner.complete(source, int(cursor) if cursor is not None else None)
            }

    def objects(self, params: dict[str, Any]) -> dict[str, Any]:
        from . import tessellate

        with self.lock:
            if params.get("run") != self.run_id or self.run_id == 0:
                raise self._error(NO_RUN, f"run {params.get('run')!r} is not the current run")
            registry = self.runner.registry
            if (id(registry), registry.calls) != self._built_from:
                self.model = self._build(registry.items, [], None)
                self._built_from = (id(registry), registry.calls)
            if self.model is None:
                return {"model": None, "objects": []}
            return {"model": self.model.data, "objects": tessellate.object_infos(self.model)}


def _rgba(info: dict[str, Any]) -> tuple[float, float, float, float] | None:
    color = info.get("color")
    if not isinstance(color, str) or not color.startswith("#") or len(color) < 7:
        return None
    r, g, b = (int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    alpha = info.get("alpha")
    return (r, g, b, 1.0 if alpha is None else float(alpha))


def setup(server: Any) -> Handlers:
    handlers = Handlers(server)
    for name in METHODS:
        server.method(name)(getattr(handlers, name))
    return handlers
