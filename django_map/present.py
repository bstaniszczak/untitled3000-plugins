"""Texts the Django map shows: hover tips, the rows of the URLs pane, quick panel hints
(pure, standard library only)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

STATIC_NOTE = "_static mode: read from the source, not from Django_"

type Shown = Callable[[str | None], str]
"""A backend path → how it is shown (relative to the project when it is inside it)."""


def place(entry: Mapping[str, Any], shown: Shown) -> str:
    file = entry.get("file")
    if not file:
        return ""
    line = entry.get("line")
    return f"{shown(str(file))}:{line}" if line else shown(str(file))


def view_text(entry: Mapping[str, Any]) -> str:
    kind = entry.get("kind")
    view = str(entry.get("view") or "?")
    if kind == "class":
        return f"`{view}` (class-based)"
    if kind == "include":
        return f"`{view}` (included URLs)"
    if kind == "admin":
        return f"`{view}` (admin)"
    return f"`{view}`"


def admin_text(info: Mapping[str, Any]) -> str:
    """What an URL the admin generates is: ``admin changelist of `shop.Order` →
    `OrderAdmin```, ``admin site `admin`: index``."""
    action = str(info.get("action") or "")
    model = info.get("model")
    if model:
        admin = info.get("model_admin")
        text = f"admin {action} of `{model}` → " + (
            f"`{str(admin).rpartition('.')[2]}`" if admin else "`ModelAdmin` (no own class)"
        )
        return text + ("" if info.get("exact", True) else " — app label guessed")
    site_class = info.get("site_class")
    text = f"admin site `{info.get('site', 'admin')}`: {action}"
    return text + (f" (`{str(site_class).rpartition('.')[2]}`)" if site_class else "")


def url_hover(
    name: str, matches: Iterable[Mapping[str, Any]], *, static: bool, shown: Shown
) -> str:
    matches = list(matches)
    if not matches:
        text = f"**URL `{name}`**: no URL pattern has this name"
        return text + ("\n\n" + STATIC_NOTE if static else "")
    parts: list[str] = []
    for m in matches:
        lines = [f"**URL `{m.get('full_name') or name}`** → `{m.get('route', '')}`"]
        info = m.get("admin")
        lines.append(admin_text(info) if isinstance(info, Mapping) else f"view: {view_text(m)}")
        decorators = m.get("decorators") or []
        if decorators:
            lines.append("decorators: " + " ".join(f"`@{d}`" for d in decorators))
        where = place(m, shown)
        if where:
            lines.append(where)
        parts.append("\n\n".join(lines))
    text = "\n\n---\n\n".join(parts)
    return text + ("\n\n" + STATIC_NOTE if static else "")


def template_hover(result: Mapping[str, Any], *, static: bool, shown: Shown) -> str:
    name = str(result.get("name", ""))
    path = result.get("path")
    if path:
        app = result.get("app")
        text = f"**Template `{name}`** → `{shown(str(path))}`" + (f" (app {app})" if app else "")
    else:
        tried = list(result.get("tried") or [])
        text = f"**Template `{name}`**: not found" + (
            f" (looked in {len(tried)} places)" if tried else ""
        )
    return text + ("\n\n" + STATIC_NOTE if static else "")


def url_rows(urls: Iterable[Mapping[str, Any]], shown: Shown) -> list[dict[str, Any]]:
    """What the URLs pane lists (``index`` = the position in the plugin's URL list)."""
    rows: list[dict[str, Any]] = []
    for i, u in enumerate(urls):
        rows.append(
            {
                "index": i,
                "route": u.get("route", ""),
                "name": u.get("full_name") or "",
                "namespace": u.get("namespace") or "",
                "app": u.get("app") or "",
                "view": u.get("view") or "",
                "kind": u.get("kind") or "",
                "decorators": list(u.get("decorators") or []),
                "where": place(u, shown),
                "i18n": bool(u.get("i18n")),
                "admin": bool(u.get("admin")),
                "can_open": bool(u.get("file")),
            }
        )
    return rows


def mode_text(mode: str, info: Mapping[str, Any] | None, reason: str) -> str:
    """One line for the panes: which Django, or why static mode."""
    if mode == "live" and info:
        return (
            f"Django {info.get('django', '?')} · Python {info.get('python', '?')} · "
            f"{info.get('settings_module', '')}"
        )
    if mode == "static":
        return "static mode (read from the source)" + (f": {reason}" if reason else "")
    if mode == "none":
        return reason or "not a Django project"
    return "starting…"
