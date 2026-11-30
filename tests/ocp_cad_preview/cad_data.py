"""Data of the CAD preview's tests that needs neither the editor API nor CadQuery: the
recorded sample model, ObjectInfo / LogLine / RunResult records as the backend sends them.
(tests/ocp_cad_preview also runs in the CAD backend jobs' environment, without the editor.)"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SAMPLE = Path(__file__).with_name("data") / "sample_model.json"


def sample_model() -> dict[str, Any]:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def obj(path: str, file: Any, line: int, color: str, **extra: Any) -> dict[str, Any]:
    return {
        "path": path,
        "name": path.rsplit("/", 1)[-1],
        "parent": None,
        "kind": "cadquery.Workplane",
        "file": file,
        "line": line,
        "color": color,
        "alpha": 1.0,
        "edge_color": "#707070",
        "debug": False,
        "children": [],
        **extra,
    }


def log(level: str, message: str) -> dict[str, Any]:
    return {"time": 1_700_000_000.0, "level": level, "message": message}


def error_result(file: str, line: int, message: str = "boom") -> dict[str, Any]:
    return {
        "run": 9,
        "status": "error",
        "library": "cadquery",
        "model": None,
        "objects": [],
        "variables": [],
        "error": {
            "type": "ValueError",
            "message": message,
            "frames": [
                {"file": "/elsewhere/lib.py", "line": 40, "name": "helper", "text": "x"},
                {"file": file, "line": line, "name": "<module>", "text": "raise"},
                {"file": "/site-packages/cadquery/cq.py", "line": 99, "name": "f", "text": ""},
            ],
        },
        "log": [log("stderr", "Traceback …")],
        "duration_ms": 10,
    }
