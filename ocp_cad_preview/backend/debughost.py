"""The CAD preview inside a program the editor **debugs** (*CAD: Debug Script*, plugin API
1.3 debug sessions): the runner module ``_debug/u3k_cad_debug.py`` makes a
:class:`DebugHost`, puts it into ``builtins`` as ``__u3k_cad__`` and runs the script with
its ``show_object`` / ``show`` / ``debug`` / ``log`` / ``rand_color``. At every stop the shim
evaluates in the stopped frame (debugpy ``evaluate``, context ``clipboard``):

* ``__u3k_cad__.snapshot(locals(), seq)`` — the objects shown so far **plus the CAD objects
  among the frame's locals** (``Shown.local``), tessellated here, in the debuggee (the
  vendored ocp_tessellate is loaded from this package) → a ``Snapshot``;
* ``__u3k_cad__.call(method, params_json, scope)`` — ``pick``, ``measure``, ``inspect``,
  ``export`` on the last snapshot, answered by the backend's own
  :class:`~.server.Handlers` (the same protocol as ``backend/server.py``) →
  ``{"result": …}`` or ``{"error": {code, message}}``.

Each answer is JSON written to a file in the shim's folder (``out``; the call returns the
file's path) or, without a folder (a program in a container), returned as the JSON text
itself. After the script ends (also with an error) :meth:`DebugHost.final` writes
``final.json``: the objects shown by the whole run.

``Snapshot`` = ``{run ("debug:<seq>"), status: "ok", model, objects: [ObjectInfo],
variables: [VarInfo], locals: [name], skipped: [name], errors: [str], duration_ms}``
(``locals``: the frame's CAD objects shown, ``skipped``: those left out — more than
``MAX_LOCALS``, or the model grew over ``MAX_BYTES``). ``final.json`` = the same with
``run`` ``"debug:final"``, no locals, and ``status`` / ``error`` (``ErrorInfo``) of the run.

Bounded: at most ``MAX_LOCALS`` locals are tessellated, a snapshot over ``MAX_BYTES`` of
JSON drops the locals; the shim gives up waiting after its own timeout.
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

from . import libs
from .runner import (
    Places,
    ScriptApi,
    Shown,
    ShowRegistry,
    _is_plain_variable,  # pyright: ignore[reportPrivateUsage]
    error_info,
    variables,
)

MAX_LOCALS = 50
MAX_BYTES = 64 * 1024 * 1024
CALLS = ("pick", "measure", "inspect", "export")


def _identities(value: Any) -> set[int]:
    """``value`` and the shape objects it wraps (``wrapped``; a build123d builder's
    ``_obj``), by identity."""
    keys = {id(value)}
    for attr in ("wrapped", "_obj"):
        try:
            inner = getattr(value, attr, None)
            wrapped = getattr(inner, "wrapped", None) if inner is not None else None
        except Exception:
            continue
        keys.update(id(x) for x in (inner, wrapped) if x is not None)
    return keys


class HostError(Exception):
    """What ``server.Error`` raises inside the debuggee."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class _LocalServer:
    """The parts of the editor's backend ``Server`` the handlers use."""

    Error = HostError

    def progress(self, value: Any) -> None:
        pass

    def log(self, *parts: Any) -> None:
        print("[cad]", *parts, file=sys.stderr)


class DebugHost:
    """The script's functions and the snapshots of one debugged run."""

    def __init__(
        self,
        settings: dict[str, Any] | None = None,
        out: str | None = None,
        script: str = "",
        root: str = "",
    ) -> None:
        self.settings = dict(settings or {})
        self.out = out if out and os.path.isdir(out) else None
        self.script = script
        self.root = root or (os.path.dirname(script) if script else os.getcwd())
        self.registry = ShowRegistry()
        self.api = ScriptApi(self.registry, self._log)
        self.handlers: Any = None  # server.Handlers on the last snapshot
        self._calls = 0

    # -- the script's log() -------------------------------------------------------------
    @staticmethod
    def _log(level: str, message: str) -> None:
        stream = sys.stdout if level in ("info", "stdout") else sys.stderr
        print(message if level in ("info", "stdout") else f"{level}: {message}", file=stream)

    # -- answers ------------------------------------------------------------------------
    def _emit(self, stem: str, data: Any) -> str:
        text = json.dumps(data, separators=(",", ":"), default=str)
        if self.out is None:
            return text
        path = os.path.join(self.out, f"{stem}.json")
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
        return path

    def _model(self, items: list[Shown]) -> Any:
        from . import tessellate

        return tessellate.build(items, self.settings, log=self._log)

    def _frame_locals(self, scope: Any, shown: list[Shown]) -> tuple[list[Shown], list[str]]:
        """The CAD objects among ``scope``'s variables that are not shown already (nor
        the same shape: a build123d builder whose ``part`` was shown)."""
        seen = {k for s in shown for k in _identities(s.obj)}
        names = {s.name for s in shown}
        picked: list[Shown] = []
        skipped: list[str] = []
        for name, value in list(dict(scope or {}).items()):
            if name.startswith("_") or not _is_plain_variable(name, value):
                continue
            keys = _identities(value)
            if keys & seen or not libs.is_cad(value):
                continue
            seen |= keys
            if len(picked) >= MAX_LOCALS:
                skipped.append(name)
                continue
            label, n = name, 2
            while label in names:
                label = f"{name}({n})"
                n += 1
            names.add(label)
            picked.append(Shown(value, label, local=True))
        return picked, skipped

    def _handlers(self, model: Any, run: str, scope: Any) -> Any:
        from .server import Handlers

        handlers = Handlers(_LocalServer())
        handlers.warm_hints = False
        handlers.model = model
        handlers.run_id = run  # type: ignore[assignment]  # a string here: "debug:<seq>"
        handlers.settings = dict(self.settings)
        handlers.libraries = [lib for lib in libs.LIBRARIES if lib in sys.modules]
        handlers.runner.namespace = dict(scope or {})
        return handlers

    # -- at a stop ----------------------------------------------------------------------
    def snapshot(self, scope: Any = None, seq: int = 0) -> str:
        """The shown objects + the CAD locals of ``scope``, tessellated (``Snapshot``)."""
        from . import tessellate

        start = time.perf_counter()
        run = f"debug:{seq}"
        shown = list(self.registry.items)
        local_items, skipped = self._frame_locals(scope, shown)
        model = self._model([*shown, *local_items])
        data = model.data
        if local_items and data is not None and len(json.dumps(data)) > MAX_BYTES:
            skipped = [*(s.name for s in local_items), *skipped]
            local_items = []
            model = self._model(shown)
            data = model.data
        self.handlers = self._handlers(model, run, scope)
        tops = set(model.tops)
        return self._emit(
            f"snapshot-{seq}",
            {
                "run": run,
                "status": "ok",
                "model": data,
                "objects": tessellate.object_infos(model) if data is not None else [],
                "variables": variables(dict(scope or {})),
                "locals": [s.name for s in local_items if f"/{tessellate.ROOT}/{s.name}" in tops],
                "skipped": skipped,
                "errors": list(model.errors),
                "duration_ms": round((time.perf_counter() - start) * 1000, 1),
            },
        )

    def call(self, method: str, params: str | dict[str, Any], scope: Any = None) -> str:
        """``pick`` / ``measure`` / ``inspect`` / ``export`` on the last snapshot."""
        self._calls += 1
        stem = f"call-{self._calls}"
        try:
            args = json.loads(params) if isinstance(params, str) else dict(params)
            if method not in CALLS:
                raise HostError(2002, f"unknown method {method!r}")
            if self.handlers is None:
                raise HostError(2001, "no snapshot at this stop")
            if scope is not None:
                self.handlers.runner.namespace = dict(scope)
            result = getattr(self.handlers, method)(args)
        except HostError as e:
            return self._emit(stem, {"error": {"code": e.code, "message": e.message}})
        except Exception as e:
            return self._emit(stem, {"error": {"code": 0, "message": f"{type(e).__name__}: {e}"}})
        return self._emit(stem, {"result": result})

    # -- at the end ---------------------------------------------------------------------
    def final(self, exc: BaseException | None = None) -> str | None:
        """``final.json``: what the whole run showed, and its error (no folder: nothing)."""
        if self.out is None:
            return None
        from . import tessellate

        error = None
        if exc is not None:
            here = os.path.dirname(os.path.abspath(__file__))
            error = error_info(exc, Places(self.root, self.script, [here]))
        try:
            model = self._model(list(self.registry.items))
        except Exception as e:  # never hide the script's own error behind ours
            print(f"[cad] the final model failed: {type(e).__name__}: {e}", file=sys.stderr)
            return None
        data = model.data
        return self._emit(
            "final",
            {
                "run": "debug:final",
                "status": "error" if error else "ok",
                "model": data,
                "objects": tessellate.object_infos(model) if data is not None else [],
                "variables": [],
                "locals": [],
                "skipped": [],
                "errors": list(model.errors),
                "error": error,
            },
        )
