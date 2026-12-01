"""tests/ocp_cad_preview also runs in the CAD backend jobs' Python (CadQuery or build123d,
no editor): the tests of the editor side need the editor's API and are left out there."""

from __future__ import annotations

import importlib.util

collect_ignore = (
    []
    if importlib.util.find_spec("untitled3000") is not None
    else ["test_plugin.py", "test_plugin_13.py", "test_manifest.py"]
)
