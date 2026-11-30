"""What a tab's results panel shows, kept in the editor between runs: the result sets of
the last run (with the page on screen) and the messages. The panel's page can be created
late or reloaded; it is then sent everything again (:meth:`ResultsModel.replay`).

Also the texts of the Messages tab. Standard library only."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

MAX_MESSAGES = 500
SUMMARY_CHARS = 60


def summary(sql: str, width: int = SUMMARY_CHARS) -> str:
    """The statement on one line, cut to ``width`` characters."""
    one = re.sub(r"\s+", " ", sql).strip()
    return one if len(one) <= width else one[: width - 1] + "…"


def _rows(n: int) -> str:
    return f"{n} row" if n == 1 else f"{n} rows"


def duration(ms: int | None) -> str:
    if ms is None:
        return ""
    if ms < 1000:
        return f"{ms} ms"
    return f"{ms / 1000:.2f} s"


def outcome_text(out: dict[str, Any], sql: str) -> tuple[str, str]:
    """``(level, text)`` of the Messages tab for one statement's outcome (``execute``'s
    progress): rows returned, rows affected, or the error."""
    took = duration(out.get("duration_ms"))
    where = summary(sql)
    if out.get("kind") == "error":
        if out.get("cancelled"):
            return "warning", f"{where} — cancelled ({out.get('message', '')})"
        return "error", f"{where} — {out.get('message', 'error')}"
    result = out.get("result")
    if result is not None:
        shown = len(result.get("rows", []))
        total = result.get("total")
        if total is not None:
            what = _rows(int(total))
        elif result.get("has_more"):
            what = f"more than {_rows(shown)}"
        else:
            what = _rows(shown)
        return "info", f"{where} — {what} ({took})"
    status = out.get("status")
    count = out.get("rowcount")
    parts = []
    if status:
        parts.append(str(status))
    if count is not None:
        parts.append(f"{_rows(int(count))} affected")
    text = ", ".join(parts) if parts else "done"
    return "info", f"{where} — {text} ({took})"


@dataclass
class ResultsModel:
    results: list[dict[str, Any]] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)
    running: bool = False
    connection: str = ""

    def reset(self, connection: str) -> dict[str, Any]:
        """A new run: the old results go, the messages stay."""
        self.results.clear()
        self.running = True
        self.connection = connection
        return {"kind": "reset", "running": True, "connection": connection}

    def finish(self) -> dict[str, Any]:
        self.running = False
        return {"kind": "state", "running": False}

    def message(self, level: str, text: str, *, now: float | None = None) -> dict[str, Any]:
        stamp = time.strftime("%H:%M:%S", time.localtime(now))
        msg = {"level": level, "text": text, "time": stamp}
        self.messages.append(msg)
        del self.messages[:-MAX_MESSAGES]
        return {"kind": "message", **msg}

    def add_result(self, result: dict[str, Any], sql: str, index: int) -> dict[str, Any]:
        entry = {
            **result,
            "title": f"{len(self.results) + 1}: {summary(sql, 24)}",
            "sql": summary(sql, 400),
            "index": index,
        }
        self.results.append(entry)
        return {"kind": "result", "result": entry}

    def page(self, page: dict[str, Any]) -> dict[str, Any] | None:
        """A page of rows of a result (``fetch``); None when the result is gone."""
        for r in self.results:
            if r.get("id") == page.get("id"):
                r.update(
                    rows=page.get("rows", []),
                    offset=page.get("offset", 0),
                    has_more=page.get("has_more", False),
                    total=page.get("total"),
                )
                return {
                    "kind": "rows",
                    **{k: r[k] for k in ("id", "rows", "offset", "has_more", "total")},
                }
        return None

    def clear_messages(self) -> dict[str, Any]:
        self.messages.clear()
        return {"kind": "clear_messages"}

    def replay(self, **extra: Any) -> dict[str, Any]:
        return {
            "kind": "replay",
            "results": list(self.results),
            "messages": list(self.messages),
            "running": self.running,
            "connection": self.connection,
            **extra,
        }
