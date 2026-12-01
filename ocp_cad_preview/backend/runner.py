"""Running a CadQuery / build123d script and keeping what it showed — the part of the
backend that needs neither OCP nor a CAD library (tested without them).

A :class:`Runner` executes the script text as ``__main__`` (``__file__``, ``sys.path[0]`` =
the script's folder, the working folder = the project root), after purging every module
loaded from inside the project (jig libraries are imported afresh). The script gets the
CQ-editor / ocp_vscode functions (:class:`ScriptApi`): ``show_object``, ``show``,
``debug``, ``log``, ``rand_color`` — and ``import ocp_vscode`` gives the same functions
(a stand-in module; the real one would talk to another viewer). Everything a script
writes to stdout / stderr, its warnings and ``log()`` become log lines.
"""

from __future__ import annotations

import builtins
import code
import contextlib
import datetime
import functools
import importlib
import io
import linecache
import os
import random
import re
import reprlib
import sys
import time
import traceback
import types
import warnings
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import libs

LogSink = Callable[[dict[str, Any]], None]

INJECTED = ("show_object", "show", "debug", "log", "rand_color")
# CQ-editor's debug(): red, 60 % transparent
DEBUG_COLOR = "#ff0000"
DEBUG_ALPHA = 0.4
MAX_VARIABLES = 1000
# every project / script folder a run of this process loaded modules from (sys.modules is
# process-wide): their modules are purged too
_SEEN_ROOTS: dict[str, None] = {}


def log_line(level: str, message: str) -> dict[str, Any]:
    """A ``LogLine`` record."""
    return {
        "time": datetime.datetime.now().isoformat(timespec="milliseconds"),
        "level": level,
        "message": message,
    }


# -- shown objects ----------------------------------------------------------------------
@dataclass
class Shown:
    """One ``show_object`` / ``show`` / ``debug`` call's object."""

    obj: Any
    name: str
    file: str | None = None
    line: int | None = None
    color: Any = None  # as the script gave it (a name, "#rrggbb", a tuple, a Color …)
    alpha: float | None = None  # opacity, 1 = opaque
    edge_color: Any = None
    debug: bool = False
    local: bool = False  # a local of a stopped frame (the debugger), not shown by the script


class ShowRegistry:
    """The objects shown by a run (and the console after it), in order. An explicit name
    shown again replaces the earlier object (CQ-editor); a derived name gets a suffix."""

    def __init__(self) -> None:
        self.items: list[Shown] = []
        self.calls = 0

    def add(self, shown: Shown, *, explicit: bool) -> None:
        self.calls += 1
        names = [s.name for s in self.items]
        if explicit and shown.name in names:
            self.items[names.index(shown.name)] = shown
            return
        base, n = shown.name, 2
        while shown.name in names:
            shown.name = f"{base}({n})"
            n += 1
        self.items.append(shown)


def _opacity(transparency: Any) -> float | None:
    if transparency is None:
        return None
    return min(max(1.0 - float(transparency), 0.0), 1.0)


def _caller() -> tuple[types.FrameType | None, str | None, int | None]:
    """The frame that called the script function (two levels up from here)."""
    frame = sys._getframe(2)
    # skip our own helper frames (show → _show)
    while frame is not None and frame.f_globals.get("__name__") == __name__:
        frame = frame.f_back
    if frame is None:
        return None, None, None
    return frame, frame.f_code.co_filename, frame.f_lineno


def _derived_name(obj: Any, frame: types.FrameType | None) -> str:
    """The variable the caller holds ``obj`` in (CQ-editor), else its type's name."""
    if frame is not None:
        for scope in (frame.f_locals, frame.f_globals):
            for key, value in list(scope.items()):
                if value is obj and not key.startswith("_"):
                    return key
    return type(obj).__name__


class ScriptApi:
    """The functions a script gets (CQ-editor / ocp_vscode compatible)."""

    def __init__(self, registry: ShowRegistry, log: Callable[[str, str], None]) -> None:
        self.registry = registry
        self._log = log

    def _show(
        self,
        obj: Any,
        name: Any,
        color: Any,
        alpha: float | None,
        edge_color: Any,
        frame: types.FrameType | None,
        file: str | None,
        line: int | None,
        debug: bool = False,
    ) -> None:
        explicit = name is not None
        label = str(name) if explicit else _derived_name(obj, frame)
        shown = Shown(obj, label, file, line, color, alpha, edge_color, debug)
        self.registry.add(shown, explicit=explicit)

    def show_object(
        self, obj: Any, name: Any = None, options: dict[str, Any] | None = None, **kwargs: Any
    ) -> None:
        """CQ-editor's ``show_object``: ``options`` ``color`` (a name, ``"#rrggbb"``, an
        RGB tuple of ints 0-255 or floats 0-1), ``alpha`` (**transparency**, 0 = opaque, as
        in CQ-editor), ``rgba`` (RGB + transparency), ``edgecolor`` / ``edge_color``.
        Keywords ``color`` / ``alpha`` (ocp_vscode style: alpha = opacity) work too."""
        frame, file, line = _caller()
        opts = dict(options or {})
        color = opts.get("color")
        alpha = _opacity(opts.get("alpha"))
        rgba = opts.get("rgba")
        if rgba is not None:
            rgba = tuple(rgba)
            color = rgba[:3]
            if len(rgba) > 3:
                alpha = _opacity(rgba[3])
        edge = opts.get("edgecolor", opts.get("edge_color"))
        if kwargs.get("color") is not None:
            color = kwargs["color"]
        if kwargs.get("alpha") is not None:
            alpha = float(kwargs["alpha"])
        self._show(obj, name, color, alpha, edge, frame, file, line)

    def show(
        self,
        *objs: Any,
        names: list[Any] | None = None,
        colors: list[Any] | None = None,
        alphas: list[Any] | None = None,
        **_ignored: Any,
    ) -> None:
        """ocp_vscode's ``show`` (the objects, ``names``, ``colors``, ``alphas`` = opacity;
        its viewer options are ignored)."""
        frame, file, line = _caller()
        for i, obj in enumerate(objs):
            name = names[i] if names and i < len(names) else None
            color = colors[i] if colors and i < len(colors) else None
            alpha = alphas[i] if alphas and i < len(alphas) else None
            alpha = None if alpha is None else float(alpha)
            self._show(obj, name, color, alpha, None, frame, file, line)

    def debug(self, obj: Any, name: Any = None, *_args: Any, **_kwargs: Any) -> None:
        """CQ-editor's ``debug``: shown in red, semi-transparent, marked as debug."""
        frame, file, line = _caller()
        self._show(obj, name, DEBUG_COLOR, DEBUG_ALPHA, None, frame, file, line, debug=True)

    def log(self, *parts: Any) -> None:
        """CQ-editor's ``log``: a line in the Log pane."""
        self._log("info", " ".join(str(p) for p in parts))

    @staticmethod
    def rand_color(alpha: float = 0.0, cfloat: bool = False) -> Any:
        """CQ-editor's ``rand_color``: an options dict ``{"alpha", "color"}`` (ints), or
        with ``cfloat`` an RGBA tuple of floats."""
        lower, upper = 10, 100
        if cfloat:
            return (
                random.randint(lower, upper) / 255,
                random.randint(lower, upper) / 255,
                random.randint(lower, upper) / 255,
                alpha,
            )
        return {
            "alpha": alpha,
            "color": (
                random.randint(lower, upper),
                random.randint(lower, upper),
                random.randint(lower, upper),
            ),
        }

    def show_all(self, *_args: Any, **_kwargs: Any) -> None:
        """ocp_vscode's ``show_all``: every CAD object of the caller's variables."""
        frame, file, line = _caller()
        if frame is None:
            return
        for key, value in list(frame.f_locals.items()):
            if not key.startswith("_") and libs.is_cad(value):
                self._show(value, key, None, None, None, frame, file, line)

    def names(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in INJECTED}

    def ocp_vscode_module(self) -> types.ModuleType:
        """A stand-in for ``ocp_vscode``: ``show``, ``show_object``, ``show_all`` show in
        this preview; its other functions (``set_port``, ``set_defaults`` …) do nothing."""
        mod = _StandIn("ocp_vscode")
        mod.__doc__ = "OCP CAD preview's stand-in for ocp_vscode"
        vars(mod).update(
            show=self.show,
            show_object=self.show_object,
            show_all=self.show_all,
            debug=self.debug,
            __all__=[*_OCP_VSCODE_NAMES],
        )
        return mod


_OCP_VSCODE_NAMES = (
    "show",
    "show_object",
    "show_all",
    "set_port",
    "get_port",
    "set_defaults",
    "get_defaults",
    "reset_defaults",
    "set_viewer_config",
    "reset_show",
    "show_clear",
    "set_colormap",
    "get_colormap",
    "unset_colormap",
    "save_screenshot",
    "Camera",
    "Collapse",
    "Animation",
    "ColorMap",
)


def _nothing(*_args: Any, **_kwargs: Any) -> None:
    return None


class _Anything:
    """An attribute bag for ocp_vscode's enums (``Camera.RESET`` …)."""

    def __getattr__(self, name: str) -> Any:
        return name

    def __call__(self, *_args: Any, **_kwargs: Any) -> Any:
        return self


class _StandIn(types.ModuleType):
    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return _Anything() if name[:1].isupper() else _nothing


# -- paths ------------------------------------------------------------------------------
def _norm(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.realpath(path))


def _env_dirs() -> list[str]:
    dirs = {sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix}
    return [_norm(d) for d in dirs if d]


_ENV_PARTS = {"site-packages", "dist-packages", ".venv", "venv", "__pypackages__"}


class Places:
    """Which files belong to the project (not to its environment or to this backend)."""

    def __init__(
        self, root: str, script: str | None, own: list[str], more_roots: list[str] | None = None
    ) -> None:
        roots = [root, *(more_roots or [])]
        self.roots = list(dict.fromkeys(_norm(r) for r in roots if r))
        self.script = _norm(script) if script else ""
        self.excluded = [*_env_dirs(), *(_norm(d) for d in own)]

    def in_project(self, path: str) -> bool:
        if not path or path.startswith("<"):
            return False
        p = _norm(path)
        if self.script and p == self.script:
            return True
        root = next((r for r in self.roots if _inside(p, r)), None)
        if root is None:
            return False
        rel_parts = Path(os.path.relpath(p, root)).parts
        if any(part.lower() in _ENV_PARTS for part in rel_parts):
            return False
        return not any(_inside(p, d) for d in self.excluded)


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("\\/") + os.sep)


def module_paths(mod: Any) -> list[str]:
    try:
        f = getattr(mod, "__file__", None)
        if f:
            return [str(f)]
        return [str(p) for p in list(getattr(mod, "__path__", None) or [])]
    except Exception:
        return []


MAX_IMPORTS = 200


def project_imports(places: Places, script: str | None = None) -> list[str]:
    """The files of the project's own modules that are loaded now (after a run: what the
    script imported from the project, since a run purges them first), without the script
    itself; sorted, at most ``MAX_IMPORTS``."""
    own = _norm(script) if script else ""
    found: dict[str, None] = {}
    for name, mod in list(sys.modules.items()):
        if name == "__main__":
            continue
        for path in module_paths(mod):
            if not path.endswith((".py", ".pyw")) or not places.in_project(path):
                continue
            if own and _norm(path) == own:
                continue
            found[os.path.abspath(path)] = None
    return sorted(found)[:MAX_IMPORTS]


def purge_project_modules(places: Places) -> list[str]:
    """Forget every module imported from inside the project (re-imported by the next
    run); the names, sorted."""
    gone = []
    for name, mod in list(sys.modules.items()):
        if name == "__main__":
            continue
        paths = module_paths(mod)
        if paths and all(places.in_project(p) for p in paths):
            del sys.modules[name]
            gone.append(name)
    importlib.invalidate_caches()
    return sorted(gone)


# -- errors -----------------------------------------------------------------------------
def type_name(value: Any) -> str:
    """``cadquery.Workplane``, ``build123d.Box``, ``int``, ``numpy.ndarray`` …"""
    t = value if isinstance(value, type) else type(value)
    module = t.__module__ or ""
    root = module.split(".")[0]
    if module == "builtins":
        return t.__qualname__
    if root in ("cadquery", "build123d"):
        return f"{root}.{t.__qualname__}"
    return f"{module}.{t.__qualname__}"


def error_info(exc: BaseException, places: Places) -> dict[str, Any]:
    """An ``ErrorInfo``: frames inside the project / the script only, innermost last."""
    frames = []
    for fs in traceback.extract_tb(exc.__traceback__):
        if places.in_project(fs.filename):
            text = fs.line or linecache.getline(fs.filename, fs.lineno or 0).strip()
            frames.append({"file": fs.filename, "line": fs.lineno, "name": fs.name, "text": text})
    if isinstance(exc, SyntaxError) and exc.filename and places.in_project(exc.filename):
        frames.append(
            {
                "file": exc.filename,
                "line": exc.lineno,
                "name": "<module>",
                "text": (exc.text or "").strip(),
            }
        )
    message = exc.msg if isinstance(exc, SyntaxError) else str(exc)
    return {"type": type_name(exc), "message": message, "frames": frames}


# -- output capture ---------------------------------------------------------------------
class LineWriter(io.TextIOBase):
    """A text stream that turns what is written into log lines of one level."""

    def __init__(self, level: str, emit: Callable[[str, str], None]) -> None:
        super().__init__()
        self.level = level
        self._emit = emit
        self._buf = ""

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return "utf-8"

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return False

    def write(self, s: str) -> int:
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._emit(self.level, line.rstrip("\r"))
        return len(s)

    def flush(self) -> None:
        if self._buf:
            line, self._buf = self._buf, ""
            self._emit(self.level, line)


@contextlib.contextmanager
def captured(emit: Callable[[str, str], None]) -> Iterator[None]:
    """stdout, stderr and warnings → ``emit(level, message)`` while inside."""
    out, err = LineWriter("stdout", emit), LineWriter("stderr", emit)
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err

    def showwarning(message: Any, category: Any, filename: str, lineno: int, *_: Any) -> None:
        emit("warning", f"{filename}:{lineno}: {category.__name__}: {message}")

    try:
        with warnings.catch_warnings():
            warnings.showwarning = showwarning
            yield
    finally:
        out.flush()
        err.flush()
        sys.stdout, sys.stderr = old_out, old_err


# -- variables --------------------------------------------------------------------------
_repr = reprlib.Repr()
_repr.maxstring = 80
_repr.maxother = 80
_repr.maxlist = _repr.maxtuple = _repr.maxdict = _repr.maxset = 8


def short_repr(value: Any, limit: int = 120) -> str:
    try:
        text = _repr.repr(value)
    except Exception:
        text = f"<{type_name(value)}>"
    text = re.sub(r"\s+", " ", text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _is_plain_variable(name: str, value: Any) -> bool:
    if name.startswith("__") or name in INJECTED:
        return False
    if isinstance(value, (types.ModuleType, type)):
        return False
    if isinstance(
        value,
        (
            types.FunctionType,
            types.BuiltinFunctionType,
            types.MethodType,
            types.BuiltinMethodType,
            functools.partial,
        ),
    ):
        return False
    return (type(value).__module__ or "").split(".")[0] != "typing"


def variables(namespace: dict[str, Any]) -> list[dict[str, Any]]:
    """``VarInfo`` records of a run's module namespace (no modules, functions, classes,
    dunders or the injected functions)."""
    out = []
    for name, value in list(namespace.items()):
        if not _is_plain_variable(name, value):
            continue
        out.append(
            {
                "name": name,
                "type": type_name(value),
                "value": short_repr(value),
                "cad": libs.is_cad(value),
            }
        )
        if len(out) >= MAX_VARIABLES:
            break
    return out


def detect_library(namespace: dict[str, Any], shown: list[Shown]) -> str | None:
    """``cadquery``, ``build123d``, ``mixed`` or None — from what the script imported
    and what it showed."""
    found: set[str] = set()
    values = [*list(namespace.values()), *(s.obj for s in shown)]
    for value in values:
        lib = libs.library_of(value)
        if lib:
            found.add(lib)
    if len(found) > 1:
        return "mixed"
    return found.pop() if found else None


# -- the runner -------------------------------------------------------------------------
@dataclass
class RunOutcome:
    status: str  # "ok" | "error"
    error: dict[str, Any] | None
    namespace: dict[str, Any]
    registry: ShowRegistry
    log: list[dict[str, Any]]
    exec_ms: float
    purged: list[str] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)  # project modules the run imported


class Runner:
    """Runs scripts; keeps the last run's namespace and the console on it."""

    def __init__(self, own_dirs: list[str] | None = None) -> None:
        self.own_dirs = own_dirs or [str(Path(__file__).resolve().parent)]
        self.namespace: dict[str, Any] = {}
        self.registry = ShowRegistry()
        self.api = ScriptApi(self.registry, self._log)
        self._sink: LogSink | None = None
        self._emitting = False
        self._log_lines: list[dict[str, Any]] | None = None
        self._script_dir: str | None = None
        self._console: code.InteractiveConsole | None = None
        self.file: str | None = None
        self.root: str = ""
        self._fresh_namespace(None)

    def emit(self, level: str, message: str) -> None:
        """A log line to the current request (inside a run or ``logging_to``)."""
        self._log(level, message)

    @staticmethod
    def emit_to(
        lines: list[dict[str, Any]], sink: LogSink | None, level: str, message: str
    ) -> None:
        """A log line to ``lines`` and ``sink`` (outside a run)."""
        line = log_line(level, message)
        lines.append(line)
        if sink is not None:
            sink(line)

    # log lines go to the request being handled
    def _log(self, level: str, message: str) -> None:
        if self._emitting:
            # a sink that prints: do not loop through our own stdout
            if sys.__stderr__ is not None:
                sys.__stderr__.write(message + "\n")
            return
        line = log_line(level, message)
        if self._log_lines is not None:
            self._log_lines.append(line)
        self._emitting = True
        try:
            if self._sink is not None:
                self._sink(line)
            elif self._log_lines is None:
                # outside a run (the console): log() prints
                print(message)
        finally:
            self._emitting = False

    def _fresh_namespace(self, file: str | None) -> types.ModuleType:
        module = types.ModuleType("__main__")
        module.__file__ = file  # pyright: ignore[reportAttributeAccessIssue]
        module.__builtins__ = builtins  # pyright: ignore[reportAttributeAccessIssue]
        self.registry = ShowRegistry()
        self.api = ScriptApi(self.registry, self._log)
        module.__dict__.update(self.api.names())
        self.namespace = module.__dict__
        self._console = None
        return module

    def _set_script_dir(self, folder: str) -> None:
        if self._script_dir is not None:
            with contextlib.suppress(ValueError):
                sys.path.remove(self._script_dir)
        sys.path.insert(0, folder)
        self._script_dir = folder

    def run(self, file: str, text: str, root: str, sink: LogSink | None = None) -> RunOutcome:
        """Execute ``text`` as the script ``file`` of the project ``root``."""
        script_dir = str(Path(file).resolve().parent) if file else root or os.getcwd()
        # also what earlier runs loaded from their project / script folder (another root)
        _SEEN_ROOTS.update(dict.fromkeys([root, script_dir]))
        purged = purge_project_modules(Places(root, file, self.own_dirs, list(_SEEN_ROOTS)))
        places = Places(root, file, self.own_dirs, [script_dir])
        self.file, self.root = file, root
        if root and os.path.isdir(root):
            os.chdir(root)
        self._set_script_dir(script_dir)
        # the buffer's text, also for tracebacks of unsaved edits
        linecache.cache[file] = (len(text), None, text.splitlines(True), file)
        module = self._fresh_namespace(file)
        lines: list[dict[str, Any]] = []
        self._log_lines, self._sink = lines, sink
        old_main = sys.modules.get("__main__")
        old_vscode = sys.modules.get("ocp_vscode")
        sys.modules["__main__"] = module
        sys.modules["ocp_vscode"] = self.api.ocp_vscode_module()
        # no .pyc for the project's modules: a jig edited and saved within the same second
        # (same size) would otherwise be read from a stale cache
        old_bytecode = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        error = None
        start = time.perf_counter()
        try:
            with captured(self._log):
                try:
                    exec(compile(text, file or "<script>", "exec"), module.__dict__)
                except SystemExit as e:
                    if e.code not in (None, 0):
                        error = error_info(e, places)
                except Exception as e:
                    error = error_info(e, places)
                if error is not None:
                    self._log("error", f"{error['type']}: {error['message']}")
        finally:
            elapsed = (time.perf_counter() - start) * 1000
            imports = project_imports(places, file)
            sys.dont_write_bytecode = old_bytecode
            if old_main is not None:
                sys.modules["__main__"] = old_main
            if old_vscode is not None:
                sys.modules["ocp_vscode"] = old_vscode
            else:
                sys.modules.pop("ocp_vscode", None)
            self._log_lines, self._sink = None, None
        return RunOutcome(
            "error" if error else "ok",
            error,
            self.namespace,
            self.registry,
            lines,
            elapsed,
            purged,
            imports,
        )

    @contextlib.contextmanager
    def logging_to(self, sink: LogSink | None, lines: list[dict[str, Any]]) -> Iterator[None]:
        """Log lines (e.g. of a tessellation after the run) to ``sink`` and ``lines``."""
        self._log_lines, self._sink = lines, sink
        try:
            with captured(self._log):
                yield
        finally:
            self._log_lines, self._sink = None, None

    # -- console ------------------------------------------------------------------------
    def console(self, source: str) -> dict[str, Any]:
        """One line / block in the last run's namespace (``code.InteractiveConsole``):
        ``{output, more, changed}``."""
        if self._console is None:
            self._console = code.InteractiveConsole(self.namespace, filename="<console>")
        before = self.registry.calls
        out = io.StringIO()
        more = False
        old_out, old_err = sys.stdout, sys.stderr
        old_vscode = sys.modules.get("ocp_vscode")
        sys.stdout = sys.stderr = out
        sys.modules["ocp_vscode"] = self.api.ocp_vscode_module()
        try:
            for line in source.split("\n"):
                more = self._console.push(line)
        finally:
            sys.stdout, sys.stderr = old_out, old_err
            if old_vscode is not None:
                sys.modules["ocp_vscode"] = old_vscode
            else:
                sys.modules.pop("ocp_vscode", None)
        return {
            "output": out.getvalue(),
            "more": bool(more),
            "changed": self.registry.calls != before,
        }

    def complete(self, source: str, cursor: int | None = None) -> list[str]:
        """Completions for the identifier before ``cursor`` (jedi when the environment
        has it, else ``rlcompleter``): the whole identifiers that replace the part after
        the last dot."""
        cursor = len(source) if cursor is None else max(0, min(cursor, len(source)))
        try:
            return _complete_jedi(source, cursor, self.namespace)
        except Exception:
            return _complete_rl(source[:cursor], self.namespace)


def _complete_jedi(source: str, cursor: int, namespace: dict[str, Any]) -> list[str]:
    import jedi  # pyright: ignore[reportMissingImports]

    before = source[:cursor]
    line = before.count("\n") + 1
    column = len(before) - (before.rfind("\n") + 1)
    names = [c.name for c in jedi.Interpreter(source, [namespace]).complete(line, column)]
    return _unique(n for n in names if n)[:200]


def _complete_rl(text: str, namespace: dict[str, Any]) -> list[str]:
    import rlcompleter

    m = re.search(r"[A-Za-z_][\w.]*$|$", text)
    token = m.group(0) if m else ""
    completer = rlcompleter.Completer(namespace)
    out = []
    for state in range(500):
        try:
            c = completer.complete(token, state)
        except Exception:
            break
        if c is None:
            break
        out.append(c.removesuffix("()").rstrip("(").split(".")[-1])
    return _unique(out)[:200]


def _unique(items: Any) -> list[str]:
    return list(dict.fromkeys(items))
