"""The runner module of *CAD: Debug Script*: the editor's debugger runs it as
``python -m u3k_cad_debug <script> [args…]`` (this folder on ``PYTHONPATH`` through
``ctx.debug.start(..., python_path=[…])``; the only module here, so it shadows nothing).

It loads the plugin's backend package under a private name (``_u3k_cad_backend``, never
``backend`` — a project may have its own), makes a :class:`DebugHost` (``builtins``
``__u3k_cad__``: the shim evaluates its ``snapshot`` / ``call`` at every stop), gives the
script ``show_object``, ``show``, ``debug``, ``log``, ``rand_color`` and the ``ocp_vscode``
stand-in, and runs it as ``__main__`` with ``runpy.run_path`` — the user's breakpoints bind
as in any program. The shim's settings come in the environment variable ``U3K_CAD_DEBUG``
(JSON ``{settings, out, root}``), taken out before the script runs.
"""

from __future__ import annotations

import builtins
import importlib.util
import json
import os
import runpy
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

PACKAGE = "_u3k_cad_backend"
ENV_KEY = "U3K_CAD_DEBUG"
BACKEND = Path(__file__).resolve().parent.parent


def load_backend() -> ModuleType:
    """The plugin's ``backend`` package as ``_u3k_cad_backend``."""
    mod = sys.modules.get(PACKAGE)
    if mod is not None:
        return mod
    spec = importlib.util.spec_from_file_location(
        PACKAGE, BACKEND / "__init__.py", submodule_search_locations=[str(BACKEND)]
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load the CAD backend from {BACKEND}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[PACKAGE] = mod
    spec.loader.exec_module(mod)
    return mod


def make_host(script: str, config: dict[str, Any]) -> Any:
    load_backend()
    debughost = importlib.import_module(f"{PACKAGE}.debughost")
    return debughost.DebugHost(
        config.get("settings") or {},
        config.get("out"),
        script,
        config.get("root") or os.getcwd(),
    )


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print("usage: python -m u3k_cad_debug <script> [args…]", file=sys.stderr)
        return 2
    script = os.path.abspath(argv[0])
    try:
        config = json.loads(os.environ.pop(ENV_KEY, "") or "{}")
    except ValueError:
        config = {}
    host = make_host(script, config if isinstance(config, dict) else {})
    builtins.__u3k_cad__ = host  # pyright: ignore[reportAttributeAccessIssue]
    sys.argv = [script, *argv[1:]]
    sys.path.insert(0, os.path.dirname(script))
    sys.modules["ocp_vscode"] = host.api.ocp_vscode_module()
    try:
        runpy.run_path(script, init_globals=host.api.names(), run_name="__main__")
    except SystemExit as e:
        host.final(None if e.code in (None, 0) else e)
        raise
    except BaseException as e:
        host.final(e)
        raise
    host.final(None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
