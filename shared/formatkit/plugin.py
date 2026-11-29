"""The glue to ``untitled3000.api``: the manual command, the save participant, applying a
result as a minimal edit.

**Manual command** (plugin API 1.0): snapshot the buffer, run :func:`engine.format_text`
with ``ctx.run_async`` (the GUI never waits), and on the GUI thread apply the result —
only if the tab is still open and its text is still the snapshot (anything typed in the
meantime wins; the result is dropped, never merged). The changed line hunks are replaced
inside one ``view.edit()`` (one undo step) and the selections are mapped through them. API
1.0 has no scroll or fold access: touching only the changed lines is what keeps them.

**On save** (planned plugin API 1.1, "save participants"): when the context has
``on_will_save``, a participant is registered with the tool's order (isort 10 before black
20) for Python; it returns the new full text (the editor applies it as a minimal edit and
saves) or None. Without it the plugin offers the command only — re-saving from a
``file_saved`` handler would loop and fight the user, so it is deliberately not done.
"""

from __future__ import annotations

from collections.abc import Awaitable
from pathlib import Path
from typing import Any

from untitled3000 import api

from .engine import (
    Failed,
    Formatted,
    Outcome,
    ToolSettings,
    ToolSpec,
    Unchanged,
    format_text,
    is_python,
)
from .textedit import line_hunks, map_selections

#: ``when`` of the commands (also in the manifests)
PYTHON_WHEN = "syntax == 'python'"


class FormatError(Exception):
    """A save participant's failure: the editor skips the participant and shows the
    message; :attr:`detail` (command line, stderr) is for the log."""

    def __init__(self, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


def apply_text(view: api.View, new_text: str) -> int:
    """Turn the view's text into ``new_text`` by replacing only the changed line hunks, in
    one undo step, with every selection mapped through the hunks. Returns the number of
    hunks (0: nothing changed)."""
    hunks = line_hunks(view.text(), new_text)
    if not hunks:
        return 0
    selections = [(r.a, r.b) for r in view.selections()]
    with view.edit():
        for h in reversed(hunks):  # last first: earlier offsets stay valid
            if h.start == h.end:
                view.insert(h.start, h.text)
            else:
                view.replace(api.Region(h.start, h.end), h.text)
    if selections:
        view.set_selections(map_selections(selections, hunks), 0)
    return len(hunks)


class Formatter:
    """One formatter plugin's runtime (created in ``activate``)."""

    def __init__(self, ctx: api.PluginContext, spec: ToolSpec) -> None:
        self.ctx = ctx
        self.spec = spec
        self._tasks: dict[int, api.Task] = {}
        self.save_participant: bool = False

    # -- lifecycle ----------------------------------------------------------------------------
    def activate(self) -> None:
        self.ctx.commands.register(
            self.spec.command_id, self.run_command, kind="text", when=PYTHON_WHEN
        )
        self.ctx.on_dispose(self._cancel_all)
        hook = getattr(self.ctx, "on_will_save", None)
        if callable(hook):
            disposable = hook(self.will_save, order=self.spec.order, languages=["python"])
            if isinstance(disposable, api.Disposable):
                self.ctx.subscriptions.add(disposable)
            self.save_participant = True
            self.ctx.log.info(
                f"format on save: save participant registered (order {self.spec.order})"
            )
        else:
            self.ctx.log.info(
                f"format on save needs an editor with save participants (plugin API 1.1; this "
                f"is API {api.VERSION}) — use the command {self.spec.command_id}"
            )

    def _cancel_all(self) -> None:
        tasks, self._tasks = self._tasks, {}
        for task in tasks.values():
            task.cancel()

    def settings(self) -> ToolSettings:
        return ToolSettings.from_lookup(self.ctx.settings.get_own)

    # -- the command ----------------------------------------------------------------------
    def run_command(self, c: api.CommandContext) -> None:
        """Format the active Python file with the project's tool (one undo step)."""
        view, window = c.view, c.window
        if view is None:
            return
        label = self.spec.label
        if not is_python(view.syntax, view.path):
            self._status(window, f"{label}: not a Python file")
            return
        text = view.text()
        root = window.project_root if window is not None else None
        previous = self._tasks.pop(view.id, None)
        if previous is not None:
            previous.cancel()
        coro = format_text(self.spec, text, path=view.path, root=root, settings=self.settings())
        holder: list[api.Task] = []

        def done(outcome: Outcome) -> None:
            self._forget(view.id, holder)
            self._finish(view, window, text, outcome)

        def failed(exc: BaseException) -> None:
            self._forget(view.id, holder)
            self.ctx.log.error(f"{label}: {type(exc).__name__}: {exc}")
            self._error(window, f"{label} failed: {exc}")

        task = self.ctx.run_async(coro, on_done=done, on_error=failed)
        holder.append(task)
        if not task.done:
            self._tasks[view.id] = task

    def _forget(self, view_id: int, holder: list[api.Task]) -> None:
        if holder and self._tasks.get(view_id) is holder[0]:
            del self._tasks[view_id]

    def _finish(
        self, view: api.View, window: api.Window | None, snapshot: str, outcome: Outcome
    ) -> None:
        label = self.spec.label
        if not view.is_alive:
            return
        if isinstance(outcome, Failed):
            self._report(outcome)
            self._error(window, f"{label}: {outcome.message}")
            return
        if view.text() != snapshot:
            self.ctx.log.info(f"{label}: the buffer changed while {label} ran — result dropped")
            self._status(window, f"{label}: the file changed meanwhile — run it again")
            return
        if isinstance(outcome, Unchanged):
            self._status(window, f"{label}: {self.spec.unchanged_message}")
            return
        assert isinstance(outcome, Formatted)
        n = apply_text(view, outcome.text)
        self.ctx.log.debug(f"{label}: {n} hunk(s) via {outcome.invocation.display}")
        self._status(window, f"{label}: {self.spec.done_message} ({n} change{'s' * (n != 1)})")

    def _report(self, outcome: Failed) -> None:
        line = f"{self.spec.label}: {outcome.message}"
        self.ctx.log.warning(f"{line}\n{outcome.detail}" if outcome.detail else line)

    @staticmethod
    def _status(window: api.Window | None, text: str) -> None:
        if window is not None:
            window.status_message(text)

    @staticmethod
    def _error(window: api.Window | None, text: str) -> None:
        if window is not None:
            window.show_error(text)

    # -- the save participant (plugin API 1.1) ---------------------------------------------
    def will_save(self, save: Any) -> Awaitable[str | None] | None:
        """``save``: the editor's ``WillSave`` (``view``, ``path``, ``text``, ``syntax``,
        ``reason``). Called on the GUI thread: reads the settings here; the returned
        coroutine touches no editor object. None: nothing to do."""
        settings = self.settings()
        if not settings.on_save:
            return None
        path = getattr(save, "path", None)
        path = Path(path) if path is not None else None
        if not is_python(getattr(save, "syntax", None), path):
            return None
        window = self.ctx.window  # API 1.x has no view → window link: the active window
        root = window.project_root if window is not None else None
        return self._on_save(str(save.text), path, root, settings)

    async def _on_save(
        self, text: str, path: Path | None, root: Path | None, settings: ToolSettings
    ) -> str | None:
        outcome = await format_text(self.spec, text, path=path, root=root, settings=settings)
        if isinstance(outcome, Failed):
            raise FormatError(f"{self.spec.label}: {outcome.message}", outcome.detail)
        return outcome.text if isinstance(outcome, Formatted) else None
