"""*CAD: Debug Script* — the pure parts of the shim's side (no editor objects are made
here): the debug configuration that runs ``backend/_debug/u3k_cad_debug.py``, the
expressions evaluated in the stopped frame, and reading their answers (the protocol: the
docstring of ``backend/debughost.py``).

The flow (``main.py``): ``ctx.debug.start(launch_config(…), python_path=[runner folder])``
→ at every stop ``evaluate(snapshot_expression(seq), frame_id=…, context="clipboard")`` in
the stopped frame → the snapshot's objects in the 3D preview (the shown ones plus the
frame's CAD locals, marked *debug*); ``scopes`` / ``variables`` → the Variables pane; picks,
measurements and the inspector go through ``call_expression``. After the session
``final.json`` (what the whole run showed) stays on screen.
"""

from __future__ import annotations

import ast
import asyncio
import json
from collections.abc import Awaitable, Iterable
from pathlib import Path
from typing import Any

RUNNER_MODULE = "u3k_cad_debug"
ENV_KEY = "U3K_CAD_DEBUG"
SNAPSHOT_TIMEOUT_S = 120.0
CALL_TIMEOUT_S = 60.0
FINAL = "final.json"


class DebugCallError(Exception):
    """The debuggee answered a call with an error (``{"error": {code, message}}``)."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def runner_folder(plugin_dir: Path) -> Path:
    """The folder that goes onto the debugged program's ``PYTHONPATH``."""
    return plugin_dir / "backend" / "_debug"


def launch_config(
    script: Path,
    cwd: Path,
    plugin_dir: Path,
    *,
    settings: dict[str, Any],
    out: str | None,
) -> dict[str, Any]:
    """A ``launch.json`` configuration (as a mapping) that debugs ``script`` through the
    runner module; the plugin's own frames are hidden from stepping (debugpy ``rules``)."""
    payload = {"settings": settings, "out": out, "root": str(cwd)}
    return {
        "type": "python",
        "name": f"CAD: {script.name}",
        "module": RUNNER_MODULE,
        "args": [str(script)],
        "cwd": str(cwd),
        "env": {ENV_KEY: json.dumps(payload)},
        "justMyCode": True,
        "rules": [{"path": str(plugin_dir / "backend"), "include": False}],
    }


def snapshot_expression(seq: int) -> str:
    """What is evaluated in the stopped frame: the shown objects + its CAD locals."""
    return f"__u3k_cad__.snapshot(locals(), {int(seq)})"


def call_expression(method: str, params: dict[str, Any], *, scope: bool = False) -> str:
    """A backend method on the last snapshot (``scope``: with the frame's names, for the
    inspector's expressions)."""
    args = f"{method!r}, {json.dumps(params)!r}"
    if scope:
        args += ", {**globals(), **locals()}"
    return f"__u3k_cad__.call({args})"


def answer_text(value: str) -> str:
    """The string an evaluation returned — debugpy shows it as its ``repr``."""
    try:
        text = ast.literal_eval(value)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return value
    return text if isinstance(text, str) else value


def load_answer(text: str) -> Any:
    """An answer of the debuggee: JSON itself, or the path of a JSON file."""
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        return json.loads(stripped)
    return json.loads(Path(text).read_text(encoding="utf-8"))


async def evaluate_answer(pending: Awaitable[Any], timeout: float) -> Any:
    """Await an evaluation (``Pending[EvalResult]``) and read its answer (off the GUI
    thread: the file may be large)."""
    result = await asyncio.wait_for(_awaited(pending), timeout)
    text = answer_text(str(getattr(result, "value", result)))
    return await asyncio.to_thread(load_answer, text)


async def evaluate_value(pending: Awaitable[Any], timeout: float = CALL_TIMEOUT_S) -> Any:
    """Await an evaluation (the console's): its ``EvalResult``."""
    return await asyncio.wait_for(_awaited(pending), timeout)


async def evaluate_call(pending: Awaitable[Any], timeout: float) -> Any:
    """:func:`evaluate_answer` of a ``call``: its result, or :class:`DebugCallError`."""
    out = await evaluate_answer(pending, timeout)
    if not isinstance(out, dict):
        raise DebugCallError(0, "no answer")
    error = out.get("error")
    if isinstance(error, dict):
        raise DebugCallError(int(error.get("code") or 0), str(error.get("message") or "error"))
    return out.get("result")


async def _awaited(pending: Awaitable[Any]) -> Any:
    return await pending


async def frame_variables(session: Any, frame_id: int | None) -> list[Any]:
    """The first scope's variables of the stopped frame (debugpy: *Locals*)."""
    scopes = await _awaited(session.scopes(frame_id))
    if not scopes:
        return []
    return list(await _awaited(session.variables(scopes[0].variables_reference)))


def variable_rows(variables: Iterable[Any], cad: Iterable[str]) -> list[dict[str, Any]]:
    """The Variables pane's rows of a stop: the debugger's variables (``name``, ``value``,
    ``type``), ``cad`` for the names the snapshot found to be CAD objects; the debugger's
    groups (``special variables``, ``function variables`` …) and dunders left out."""
    cad_names = set(cad)
    rows = []
    for v in variables:
        name = str(getattr(v, "name", ""))
        if not name or " " in name or name.startswith("__"):
            continue
        rows.append(
            {
                "name": name,
                "type": str(getattr(v, "type", None) or ""),
                "value": str(getattr(v, "value", "")),
                "cad": name in cad_names,
            }
        )
    return rows


def cad_names(snapshot: Any) -> list[str]:
    """The snapshot's variables that are CAD objects."""
    if not isinstance(snapshot, dict):
        return []
    return [
        str(v.get("name"))
        for v in snapshot.get("variables") or []
        if isinstance(v, dict) and v.get("cad")
    ]


def stop_place(stop: Any) -> str:
    """``part.py:12`` of a ``StoppedEvent`` (its frame), or ``""``."""
    for frame in getattr(stop, "frames", None) or []:
        if frame.id == stop.frame_id and frame.path is not None:
            line = f":{frame.line + 1}" if frame.line is not None else ""
            return f"{Path(frame.path).name}{line}"
    return ""
