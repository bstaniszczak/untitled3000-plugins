"""The plugin's settings (``ocp_cad_preview.*``), read and checked in one place: what the
backend's ``run`` gets and what the 3D page is configured with. Pure (no editor API)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from typing import Any

MODES = ("shaded", "wireframe", "transparent")
PROJECTIONS = ("ortho", "perspective")
CONTROLS = ("orbit", "trackball")
PANES = ("objects", "inspector", "variables", "console", "log", "parameters")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _float(value: Any, default: float, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    return float(min(max(float(value), lo), hi))


def _choice(value: Any, choices: tuple[str, ...], default: str) -> str:
    return value if isinstance(value, str) and value in choices else default


def _color(value: Any, default: str) -> str:
    return value.lower() if isinstance(value, str) and _COLOR.match(value) else default


@dataclass(frozen=True)
class Settings:
    """Every ``ocp_cad_preview`` setting with its default (``plugin.json`` holds the same
    defaults and the descriptions; a test keeps both in step)."""

    run_on_save: bool = True
    autoreload: bool = True
    watch_imports: bool = True
    run_timeout: float = 120.0
    clear_before_run: bool = True
    preserve_properties: bool = True
    fit_automatically: bool = False
    default_mode: str = "shaded"
    transparency: float = 0.5
    deviation: float = 0.3
    angular_tolerance: float = 0.3
    projection: str = "ortho"
    control: str = "orbit"
    grid: bool = False
    axes: bool = False
    edge_color: str = "#707070"
    default_color: str = "#e8b024"
    auto_open_panes: tuple[str, ...] = field(default=("objects", "log"))
    panes_follow_tab: bool = True
    export_stl_binary: bool = True

    @classmethod
    def read(cls, get: Callable[[str, Any], Any]) -> Settings:
        """From ``get(key, default)`` (``ctx.settings.get_own``); a bad value falls back to
        the default."""
        d = cls()
        panes = get("auto_open_panes", list(d.auto_open_panes))
        if isinstance(panes, bool):
            panes = list(PANES) if panes else []
        if not isinstance(panes, list | tuple):
            panes = list(d.auto_open_panes)
        return cls(
            run_on_save=_bool(get("run_on_save", d.run_on_save), d.run_on_save),
            autoreload=_bool(get("autoreload", d.autoreload), d.autoreload),
            watch_imports=_bool(get("watch_imports", d.watch_imports), d.watch_imports),
            run_timeout=_float(get("run_timeout", d.run_timeout), d.run_timeout, 0.0, 86400.0),
            clear_before_run=_bool(get("clear_before_run", d.clear_before_run), True),
            preserve_properties=_bool(get("preserve_properties", d.preserve_properties), True),
            fit_automatically=_bool(get("fit_automatically", d.fit_automatically), False),
            default_mode=_choice(get("default_mode", d.default_mode), MODES, d.default_mode),
            transparency=_float(get("transparency", d.transparency), d.transparency, 0.05, 1.0),
            deviation=_float(get("deviation", d.deviation), d.deviation, 0.001, 10.0),
            angular_tolerance=_float(
                get("angular_tolerance", d.angular_tolerance), d.angular_tolerance, 0.01, 1.5
            ),
            projection=_choice(get("projection", d.projection), PROJECTIONS, d.projection),
            control=_choice(get("control", d.control), CONTROLS, d.control),
            grid=_bool(get("grid", d.grid), d.grid),
            axes=_bool(get("axes", d.axes), d.axes),
            edge_color=_color(get("edge_color", d.edge_color), d.edge_color),
            default_color=_color(get("default_color", d.default_color), d.default_color),
            auto_open_panes=tuple(p for p in PANES if p in panes),
            panes_follow_tab=_bool(get("panes_follow_tab", d.panes_follow_tab), True),
            export_stl_binary=_bool(get("export_stl_binary", d.export_stl_binary), True),
        )

    @staticmethod
    def keys() -> list[str]:
        return [f.name for f in fields(Settings)]

    def defaults(self) -> dict[str, Any]:
        out = asdict(self)
        out["auto_open_panes"] = list(self.auto_open_panes)
        return out

    def run_settings(self) -> dict[str, Any]:
        """``settings`` of the backend's ``run``."""
        return {
            "deviation": self.deviation,
            "angular_tolerance": self.angular_tolerance,
            "edge_color": self.edge_color,
            "default_color": self.default_color,
            "default_alpha": 1.0,
            "transparency": self.transparency,
        }

    def viewer_config(self) -> dict[str, Any]:
        """What the 3D page is configured with (``{"kind": "config"}``)."""
        return {
            "mode": self.default_mode,
            "transparency": self.transparency,
            "ortho": self.projection == "ortho",
            "control": self.control,
            "grid": self.grid,
            "axes": self.axes,
            "edge_color": self.edge_color,
            "fit": self.fit_automatically,
        }
