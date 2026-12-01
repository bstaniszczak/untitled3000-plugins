"""What the plugin keeps of one CAD tab: the last run's result (model, objects, variables,
error), the per-object display properties the user chose, the log — and the messages the
pages get from it. Pure (no editor API); the shim in ``main.py`` drives it."""

from __future__ import annotations

import copy
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

OBJECT_MODES = ("shaded", "wireframe", "transparent", "hidden")
LOG_LIMIT = 2000
LEVELS = ("info", "warning", "error", "stdout", "stderr")


def log_line(level: str, message: str, when: float | None = None) -> dict[str, Any]:
    """A ``LogLine`` of the plugin's own (the backend sends the same shape)."""
    return {
        "time": time.time() if when is None else when,
        "level": level if level in LEVELS else "info",
        "message": message,
    }


def clean_style(raw: Any) -> dict[str, Any]:
    """A per-object style from a page: ``{"mode", "color", "alpha"}``, bad parts dropped."""
    out: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return out
    mode = raw.get("mode")
    if mode in OBJECT_MODES:
        out["mode"] = mode
    color = raw.get("color")
    if isinstance(color, str) and len(color) == 7 and color.startswith("#"):
        try:
            int(color[1:], 16)
            out["color"] = color.lower()
        except ValueError:
            pass
    alpha = raw.get("alpha")
    if isinstance(alpha, int | float) and not isinstance(alpha, bool):
        out["alpha"] = float(min(max(alpha, 0.0), 1.0))
    return out


@dataclass
class RunState:
    """One tab's runs."""

    run: Any = None
    status: str = "idle"  # idle | running | ok | error | cancelled | paused (the debugger)
    library: str | None = None
    model: dict[str, Any] | None = None
    objects: list[dict[str, Any]] = field(default_factory=list)
    variables: list[dict[str, Any]] = field(default_factory=list)
    error: dict[str, Any] | None = None
    message: str = ""  # why the last run did not finish (start failed, cancelled …)
    duration_ms: float | None = None
    styles: dict[str, dict[str, Any]] = field(default_factory=dict)
    override: str | None = None  # global display mode: None = per object
    removed: set[str] = field(default_factory=set)  # cleared from the view until the next run
    selected: str | None = None
    log: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=LOG_LIMIT))
    streamed: int = 0  # log lines of the running run already taken from progress
    runs: int = 0  # finished runs (the first one fits the camera)

    # -- runs ---------------------------------------------------------------------------------
    def begin(self) -> None:
        self.status = "running"
        self.streamed = 0
        self.message = ""

    def add_log(self, line: Any) -> dict[str, Any] | None:
        if not isinstance(line, dict) or "message" not in line:
            return None
        clean = {
            "time": line.get("time") if isinstance(line.get("time"), int | float) else time.time(),
            "level": line.get("level") if line.get("level") in LEVELS else "info",
            "message": str(line.get("message")),
        }
        self.log.append(clean)
        return clean

    def progress(self, value: Any) -> dict[str, Any] | None:
        """A progress notification of ``run`` (``{"log": LogLine}``): the line, kept."""
        if not isinstance(value, dict):
            return None
        line = self.add_log(value.get("log"))
        if line is not None:
            self.streamed += 1
        return line

    def apply(
        self, result: Any, *, preserve: bool = True, clear_before: bool = True
    ) -> list[dict[str, Any]]:
        """Take a ``RunResult``; returns the log lines it added (those not streamed)."""
        if not isinstance(result, dict):
            result = {"status": "error", "error": {"type": "ProtocolError", "message": "no result"}}
        new_lines = []
        for line in list(result.get("log") or [])[self.streamed :]:
            kept = self.add_log(line)
            if kept is not None:
                new_lines.append(kept)
        self.streamed = 0
        self.run = result.get("run", self.run)
        self.library = result.get("library") or self.library
        self.duration_ms = result.get("duration_ms")
        self.message = ""
        if result.get("status") == "ok":
            self.status = "ok"
            self.error = None
            model = result.get("model")
            objects = [o for o in result.get("objects") or [] if isinstance(o, dict)]
            if not clear_before and self.model is not None and isinstance(model, dict):
                model, objects = merge(self.model, self.objects, model, objects)
            self.model = model if isinstance(model, dict) else None
            self.objects = objects
            self.variables = [v for v in result.get("variables") or [] if isinstance(v, dict)]
            self.removed.clear()
            paths = {o.get("path") for o in self.objects}
            if preserve:
                self.styles = {p: s for p, s in self.styles.items() if p in paths}
            else:
                self.styles = {}
                self.override = None
            if self.selected not in paths:
                self.selected = None
            self.runs += 1
        else:
            self.status = "error"
            self.error = result.get("error") if isinstance(result.get("error"), dict) else None
            if self.error is None:
                self.error = {"type": "Error", "message": "the run failed", "frames": []}
            if isinstance(result.get("variables"), list):
                self.variables = [v for v in result["variables"] if isinstance(v, dict)]
        return new_lines

    def apply_snapshot(self, snap: Any, *, preserve: bool = True, final: bool = False) -> None:
        """A snapshot of the debugger (``backend/debughost.py``): its objects (the shown
        ones and the stopped frame's CAD locals) replace what is shown; ``status`` is
        ``paused`` — or, for ``final.json`` (the whole run), ``ok`` / ``error``."""
        if not isinstance(snap, dict):
            return
        self.run = snap.get("run", self.run)
        model = snap.get("model")
        self.model = model if isinstance(model, dict) else None
        self.objects = [o for o in snap.get("objects") or [] if isinstance(o, dict)]
        self.removed.clear()
        self.message = ""
        paths = {o.get("path") for o in self.objects}
        self.styles = {p: s for p, s in self.styles.items() if p in paths} if preserve else {}
        if self.selected not in paths:
            self.selected = None
        if final:
            error = snap.get("error")
            self.error = error if isinstance(error, dict) else None
            self.status = "error" if self.error is not None else "ok"
            self.variables = []
        else:
            self.status = "paused"
            self.error = None
        self.runs += 1

    def failed(self, message: str, *, cancelled: bool = False) -> None:
        """The run did not finish (the backend could not start, it was cancelled …): the
        model of the last run stays."""
        self.status = "cancelled" if cancelled else "error"
        self.message = message
        self.streamed = 0

    def replace_objects(self, result: Any) -> None:
        """The backend's ``objects`` after the console changed what is shown."""
        if not isinstance(result, dict):
            return
        model = result.get("model")
        self.model = model if isinstance(model, dict) else None
        self.objects = [o for o in result.get("objects") or [] if isinstance(o, dict)]
        self.removed.clear()

    # -- user choices -----------------------------------------------------------------------
    def set_style(self, path: str, style: Any) -> bool:
        if not any(o.get("path") == path for o in self.objects):
            return False
        merged = {**self.styles.get(path, {}), **clean_style(style)}
        if isinstance(style, dict) and style.get("reset"):
            merged = {}
        if merged:
            self.styles[path] = merged
        else:
            self.styles.pop(path, None)
        return True

    def only(self, path: str) -> None:
        """Show only ``path`` (and its parents / children): every other object hidden."""
        keep = {path}
        by_path = {o.get("path"): o for o in self.objects}
        node = by_path.get(path)
        while node is not None and node.get("parent"):
            keep.add(node["parent"])
            node = by_path.get(node["parent"])
        stack = [path]
        while stack:
            for child in (by_path.get(stack.pop()) or {}).get("children") or []:
                keep.add(child)
                stack.append(child)
        for p in by_path:
            if not isinstance(p, str):
                continue
            style = {k: v for k, v in self.styles.get(p, {}).items() if k != "mode"}
            if p not in keep:
                style["mode"] = "hidden"
            if style:
                self.styles[p] = style
            else:
                self.styles.pop(p, None)

    def show_all(self) -> None:
        for p in list(self.styles):
            style = {k: v for k, v in self.styles[p].items() if k != "mode"}
            if style:
                self.styles[p] = style
            else:
                del self.styles[p]

    def clear(self, path: str | None = None) -> None:
        """Remove ``path`` (None: every object) from the view until the next run."""
        if path is None:
            self.removed.update(str(o.get("path")) for o in self.objects)
        else:
            self.removed.add(path)
            for o in self.objects:
                if str(o.get("path", "")).startswith(path + "/"):
                    self.removed.add(str(o["path"]))
        if self.selected in self.removed:
            self.selected = None

    def find(self, path: str | None) -> dict[str, Any] | None:
        return next((o for o in self.objects if o.get("path") == path), None)

    # -- messages ------------------------------------------------------------------------------
    def page_model(self, *, fit: bool, edge_color: str | None = None) -> dict[str, Any]:
        """``{"kind": "model"}`` for the 3D page; ``edge_colors``: the objects whose edge
        colour is not ``edge_color`` (the default; three-cad-viewer's shapes carry none)."""
        edges = {}
        for o in self.objects:
            color = o.get("edge_color")
            if (
                isinstance(color, str)
                and clean_style({"color": color})
                and color.lower() != (edge_color or "").lower()
            ):
                edges[str(o.get("path"))] = color.lower()
        return {
            "kind": "model",
            "run": self.run,
            "model": self.model,
            "styles": copy.deepcopy(self.styles),
            "override": self.override,
            "removed": sorted(self.removed),
            "edge_colors": edges,
            "fit": fit,
        }

    def page_status(self, summary: str = "") -> dict[str, Any]:
        """``{"kind": "status"}``: running, ok, or an error that greys the model out."""
        return {
            "kind": "status",
            "state": self.status,
            "summary": summary,
            "duration_ms": self.duration_ms,
            "has_model": self.model is not None,
        }

    def objects_message(self, title: str = "") -> dict[str, Any]:
        rows = []
        for o in self.objects:
            path = str(o.get("path", ""))
            if path in self.removed:
                continue
            style = self.styles.get(path, {})
            rows.append(
                {
                    "path": path,
                    "name": o.get("name") or path.rsplit("/", 1)[-1],
                    "parent": o.get("parent"),
                    "kind": o.get("kind") or "",
                    "file": o.get("file"),
                    "line": o.get("line"),
                    "color": style.get("color") or o.get("color"),
                    "alpha": style.get("alpha", o.get("alpha")),
                    "mode": style.get("mode", "default"),
                    "debug": bool(o.get("debug")),
                    "children": list(o.get("children") or []),
                }
            )
        return {
            "kind": "objects",
            "title": title,
            "run": self.run,
            "status": self.status,
            "objects": rows,
            "override": self.override,
            "selected": self.selected,
        }

    def variables_message(self, title: str = "") -> dict[str, Any]:
        return {
            "kind": "variables",
            "title": title,
            "run": self.run,
            "variables": [
                {
                    "name": str(v.get("name", "")),
                    "type": str(v.get("type", "")),
                    "value": str(v.get("value", "")),
                    "cad": bool(v.get("cad")),
                }
                for v in self.variables
            ],
        }

    def problems(self) -> list[dict[str, Any]]:
        """The error of the last run as rows of the Problems tab (innermost frame first)."""
        if self.status != "error":
            return []
        if self.error is None:
            return [{"message": self.message, "file": None, "line": None}]
        from .scripts import error_summary

        head = error_summary(self.error, 1000)
        frames = [f for f in self.error.get("frames") or [] if isinstance(f, dict)]
        if not frames:
            return [{"message": head, "file": None, "line": None}]
        return [
            {
                "message": head if i == 0 else f"called from {f.get('name') or '?'}",
                "file": f.get("file"),
                "line": f.get("line"),
                "name": f.get("name"),
                "text": f.get("text"),
            }
            for i, f in enumerate(reversed(frames))
        ]


def merge(
    old_model: dict[str, Any],
    old_objects: list[dict[str, Any]],
    model: dict[str, Any],
    objects: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """*Clear before run* off: the new run's objects plus the earlier ones it does not
    replace (by path) — shown, but marked ``stale`` (they belong to an earlier run)."""
    paths = {o.get("path") for o in objects}
    kept = [{**o, "stale": True} for o in old_objects if o.get("path") not in paths]
    if not kept:
        return model, objects
    out = copy.copy(model)
    new_ids = {p.get("id") for p in model.get("parts") or [] if isinstance(p, dict)}
    old_parts = [
        p
        for p in old_model.get("parts") or []
        if isinstance(p, dict) and p.get("id") not in new_ids
    ]
    if model.get("id") == old_model.get("id"):
        out["parts"] = [*(model.get("parts") or []), *old_parts]
    return out, [*objects, *kept]
