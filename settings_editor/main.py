"""Settings Editor: a tree over the editor's settings JSON (plugin API 1.6).

The tree is generated from ``ctx.settings.schema()`` (nothing is listed by hand); the page
(``web/``) shows it, the shim reads each setting's layers (``ctx.settings.inspect``) and
writes (``ctx.settings.set`` / ``unset``, permission ``settings.write_any``). The edits are
checked and turned into the setting's new value here (``model.py``), one write at a time per
setting (``writes.py``).

Messages page → shim (``kind``): ``ready``; ``inspect`` (``keys``, none = all); ``env``;
``edit`` (``rid``, ``key``, ``scope``, ``op``, ``path``, ``mode``, ``raw``, ``name``,
``snapshot``). Shim → page: ``init`` (``entries``, ``env``, ``denied``: the editor's refusal
when the plugin may not use the settings, else None); ``layers`` (``layers``: key → both
slots of the setting, ``user`` and ``project``, and its ``default``); ``env``
(``project_open``, ``project_name``, ``trusted``); ``result`` (``rid``, ``key``, ``ok``,
``error``, ``layers``).
"""

from __future__ import annotations

import contextlib
from typing import Any

from untitled3000 import api

from .model import (
    SCOPES,
    EditError,
    Entry,
    entries_from_schema,
    layers_payload,
    plan_write,
    scope_view,
)
from .writes import WriteQueue

NAME = "settings_editor"
PANE = "settings"
TOO_OLD = "The Settings Editor needs Untitled 3000 0.8.0 or newer."


class SettingsEditor:
    def __init__(self, ctx: api.PluginContext) -> None:
        self.ctx = ctx
        self.entries: dict[str, Entry] = {}
        self.order: list[Entry] = []
        self.queue = WriteQueue()
        self.pane: api.WebSurface | None = None

    # == setup ===================================================================================
    def activate(self) -> None:
        ctx = self.ctx
        ctx.commands.register(
            "settings_editor.open",
            self.cmd_open,
            title="Preferences: Open Settings Editor",
        )
        self.pane = ctx.web_pane(PANE, title="Settings", entry="web/index.html", placement="right")
        self.pane.on_message(self.on_message)
        ctx.events.on("settings_changed", self.on_settings_changed)
        with contextlib.suppress(Exception):  # an editor without the event
            ctx.events.on("trust_changed", lambda _e: self.post_env())
        on_visible = getattr(self.pane, "on_visible", None)
        if on_visible is not None:
            on_visible(lambda visible: self.post_env() if visible else None)

    def cmd_open(self, c: api.CommandContext | None = None) -> None:
        if self.pane is not None:
            self.pane.focus()

    # == data ====================================================================================
    def load_schema(self) -> None:
        schema = self.ctx.settings.schema()  # pyright: ignore[reportAttributeAccessIssue]
        self.order = entries_from_schema(schema)
        self.entries = {e.key: e for e in self.order}

    def env(self) -> dict[str, Any]:
        window = self.ctx.window
        root = window.project_root if window is not None else None
        trusted = True
        is_trusted = getattr(self.ctx, "is_trusted", None)
        if is_trusted is not None:
            with contextlib.suppress(Exception):
                trusted = bool(is_trusted(root) if root is not None else is_trusted())
        return {
            "project_open": root is not None,
            "project_name": root.name if root is not None else "",
            "trusted": trusted,
        }

    def access_error(self) -> str | None:
        """Why the plugin may not use the settings (the editor's own message), None when it
        may: there is no "have I the permission" call, ``inspect`` of a core setting raising
        ``ValueError`` answers it."""
        if not self.order:
            return None
        try:
            self.ctx.settings.inspect(self.order[0].key)
        except ValueError as e:
            return str(e) or type(e).__name__
        except Exception:
            return None
        return None

    def layers_of(self, keys: list[str] | None = None) -> dict[str, Any]:
        """The per-scope views of ``keys`` (all settings when None): one ``inspect`` each; a
        failing one is skipped (its key goes to the log, never its value)."""
        out: dict[str, Any] = {}
        for key in keys if keys is not None else list(self.entries):
            entry = self.entries.get(key)
            if entry is None:
                continue
            try:
                out[key] = layers_payload(self.ctx.settings.inspect(key), entry)
            except Exception as e:
                self.ctx.log.warning(f"inspect failed for {key}: {type(e).__name__}")
        return out

    # == messages ================================================================================
    def post(self, message: dict[str, Any]) -> None:
        if self.pane is not None:
            self.pane.post(message)

    def post_env(self) -> None:
        self.post({"kind": "env", **self.env()})

    def on_message(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("kind")
        try:
            if kind == "ready":
                self.load_schema()
                self.post(
                    {
                        "kind": "init",
                        "entries": [e.to_json() for e in self.order],
                        "env": self.env(),
                        "denied": self.access_error(),
                    }
                )
                self.post({"kind": "layers", "layers": self.layers_of()})
            elif kind == "inspect":
                keys = msg.get("keys")
                wanted = [k for k in keys if isinstance(k, str)] if isinstance(keys, list) else None
                self.post({"kind": "layers", "layers": self.layers_of(wanted)})
            elif kind == "env":
                self.post_env()
            elif kind == "edit":
                self.handle_edit(msg)
        except Exception as e:
            self.ctx.log.error(f"message {kind!s:.20} failed: {type(e).__name__}")

    def on_settings_changed(self, event: api.Event) -> None:
        keys = [k for k in event.keys if k in self.entries] if self.entries else []
        if self.entries and (not event.keys or keys):
            self.post({"kind": "layers", "layers": self.layers_of(keys or None)})

    # == edits ===================================================================================
    def handle_edit(self, msg: dict[str, Any]) -> None:
        rid = msg.get("rid")
        key = msg.get("key")
        scope = msg.get("scope")
        if not isinstance(key, str):
            return

        def reply(error: str | None) -> None:
            self.post(
                {
                    "kind": "result",
                    "rid": rid,
                    "key": key,
                    "ok": error is None,
                    "error": error,
                    "layers": self.layers_of([key]).get(key),
                }
            )

        if scope not in SCOPES:
            reply("Choose User or Project.")
            return
        if scope == "project" and not self.env()["project_open"]:
            reply("Open a folder first: there is no project to write to.")
            return
        self.queue.submit(key, lambda: self.start_write(key, scope, msg), reply)

    def start_write(self, key: str, scope: str, msg: dict[str, Any]) -> Any:
        """Computed when its turn comes, from the setting as the earlier writes left it."""
        entry = self.entries.get(key)
        if entry is None:
            raise EditError("This is not a setting of the editor.")
        base = scope_view(self.ctx.settings.inspect(key), entry, scope)["value"]
        write = plan_write(entry, base, msg)
        target: api.SettingScope = "project" if scope == "project" else "user"
        settings = self.ctx.settings
        if write.unset:
            return settings.unset(key, scope=target)
        return settings.set(key, write.value, scope=target)


EDITOR: SettingsEditor | None = None


def activate(ctx: api.PluginContext) -> None:
    global EDITOR
    if not hasattr(ctx.settings, "schema"):
        # an editor before plugin API 1.6: only a message, nothing that could fail
        def too_old(c: api.CommandContext | None = None) -> None:
            window = c.window if c is not None else ctx.window
            if window is not None:
                window.show_error(TOO_OLD)

        ctx.commands.register(
            "settings_editor.open", too_old, title="Preferences: Open Settings Editor"
        )
        return
    EDITOR = SettingsEditor(ctx)
    EDITOR.activate()


def deactivate() -> None:
    global EDITOR
    EDITOR = None
