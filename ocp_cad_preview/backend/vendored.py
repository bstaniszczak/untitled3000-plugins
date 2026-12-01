"""The vendored packages (``_vendor/``: ocp_tessellate and its pure-Python dependencies),
imported ahead of whatever the project's environment has, without installing anything and
without leaking into the user's scripts.

:func:`load` imports the requested modules once, with ``_vendor`` first on ``sys.path`` and
every vendored top-level name (``ocp_tessellate``, ``cachetools`` …) taken out of
``sys.modules`` for the moment; afterwards the vendored modules are removed from
``sys.modules`` again and the project's own copies (if a script imported them) are put
back. The vendored modules keep working through the references they hold; a script that
imports ``cachetools`` gets the project's, never ours.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import sys
import threading
from pathlib import Path
from types import ModuleType

VENDOR = Path(__file__).resolve().with_name("_vendor")

_lock = threading.Lock()
_cache: dict[str, ModuleType] = {}


def top_level_names() -> list[str]:
    """The importable top-level names of the vendored packages (``VENDOR.json``)."""
    try:
        manifest = json.loads((VENDOR / "VENDOR.json").read_text(encoding="utf-8"))
        names = {t for p in manifest["packages"].values() for t in p["top_level"]}
    except (OSError, ValueError, KeyError):
        names = {p.stem if p.suffix == ".py" else p.name for p in VENDOR.iterdir()}
        names -= {"licenses", "README", "VENDOR"}
    return sorted(names)


def _owned(name: str, tops: list[str]) -> bool:
    return any(name == t or name.startswith(t + ".") for t in tops)


def load(*modules: str) -> dict[str, ModuleType]:
    """The vendored ``modules`` (dotted names), imported once per process: every call must
    name every module it will ever need from the first call on, since a later call cannot
    add to the same copies (the first call's list wins; others raise ``KeyError``)."""
    with _lock:
        if _cache:
            return {m: _cache[m] for m in modules}
        tops = top_level_names()
        saved = {k: v for k, v in sys.modules.items() if _owned(k, tops)}
        for k in saved:
            del sys.modules[k]
        sys.path.insert(0, str(VENDOR))
        importlib.invalidate_caches()
        try:
            for m in modules:
                _cache[m] = importlib.import_module(m)
        except BaseException:
            _cache.clear()
            raise
        finally:
            with contextlib.suppress(ValueError):
                sys.path.remove(str(VENDOR))
            for k in [k for k in sys.modules if _owned(k, tops)]:
                del sys.modules[k]
            sys.modules.update(saved)
        return dict(_cache)
