"""The pure part of the settings editor: the schema as the page gets it, the layers of a
setting as the page shows them for the user or the project scope, and the edits the page asks
for (a value at a JSON path, a key or item added or removed, a whole node as JSON) turned into
the new value of the top-level setting. Imports only the standard library, so it is tested
without an editor."""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

SCOPES: tuple[str, ...] = ("user", "project")
PathItem = str | int


class EditError(ValueError):
    """An edit that cannot be done; the text is shown next to the field."""


# -- the schema ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class Entry:
    """One setting of the editor's schema, as the page gets it."""

    key: str
    type: str = "string"
    default: Any = None
    description: str = ""
    section: str = ""
    machine: bool = False
    source: str = "core"
    docs: Mapping[str, str] = field(default_factory=dict)  # descriptions of nested paths

    def to_json(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "type": self.type,
            "default": self.default,
            "description": self.description,
            "section": self.section,
            "machine": self.machine,
            "source": self.source,
            "docs": dict(self.docs),
        }


def entries_from_schema(schema: Iterable[Any]) -> list[Entry]:
    """``ctx.settings.schema()`` as an :class:`Entry` list (same order). Fields are read with
    ``getattr`` so an editor that adds some (``docs`` is optional) never breaks the plugin;
    a duplicate key keeps its first entry."""
    out: list[Entry] = []
    seen: set[str] = set()
    for info in schema:
        key = getattr(info, "key", None)
        if not isinstance(key, str) or not key or key in seen:
            continue
        seen.add(key)
        default = getattr(info, "default", None)
        docs = getattr(info, "docs", None) or {}
        out.append(
            Entry(
                key=key,
                type=str(getattr(info, "type", "") or json_type(default)),
                default=default,
                description=str(getattr(info, "description", "") or ""),
                section=str(getattr(info, "section", "") or ""),
                machine=getattr(info, "scope", "any") == "machine",
                source=str(getattr(info, "source", "") or "core"),
                docs={str(k): str(v) for k, v in dict(docs).items()},
            )
        )
    return out


# -- JSON values --------------------------------------------------------------------------------
def json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list | tuple):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "unknown"


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def parse_json(text: str) -> Any:
    """Strict JSON (no NaN / Infinity, no comments)."""
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except json.JSONDecodeError as e:
        raise EditError(f"Not valid JSON: {e.msg} (line {e.lineno}, column {e.colno})") from None
    except ValueError as e:
        raise EditError(f"Not valid JSON: {e}") from None


def _short(text: str, limit: int = 40) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def parse_number(text: str, *, integer: bool) -> int | float:
    s = text.strip()
    if not s:
        raise EditError("Enter a number.")
    number: int | float
    try:
        number = int(s)
    except ValueError:
        try:
            number = float(s)
        except ValueError:
            raise EditError(f"“{_short(s)}” is not a number.") from None
    if not math.isfinite(number):
        raise EditError("The number must be finite.")
    if integer and isinstance(number, float):
        if not number.is_integer():
            raise EditError("An integer is needed (no fraction).")
        number = int(number)
    return number


def _expected(want: str, got: str) -> str:
    article = "an" if want[0] in "aeiou" else "a"
    return f"This needs {article} {want} (got {got})."


def coerce_to_type(value: Any, schema_type: str, default: Any = None) -> Any:
    """``value`` (already JSON) checked against a schema type. A setting that is null by
    default, or of type ``null``, takes any JSON value. Raises :class:`EditError`."""
    if schema_type == "null" or default is None:
        return value
    actual = json_type(value)
    if schema_type == "integer":
        if actual == "integer":
            return value
        if actual == "number":
            if float(value).is_integer():
                return int(value)
            raise EditError("An integer is needed (no fraction).")
        raise EditError(_expected("integer", actual))
    if schema_type == "number":
        if actual in ("integer", "number"):
            return value
        raise EditError(_expected("number", actual))
    if schema_type in ("boolean", "string", "array", "object"):
        if actual == schema_type:
            return value
        raise EditError(_expected(schema_type, actual))
    return value  # an unknown schema type: not checked


def parse_value(raw: Any, mode: str, expected: str | None, default: Any = 0) -> Any:
    """What the page typed → a JSON value. ``mode``: ``"json"`` (the text is JSON), ``"text"``
    (the plain text of an input: a string stays text, numbers are parsed), ``"bool"`` (a
    checkbox). ``expected``: the JSON type it must have (None: any). ``default`` None makes
    the setting accept any type (see :func:`coerce_to_type`)."""
    if mode == "bool":
        if not isinstance(raw, bool):
            raise EditError("A true / false value is needed.")
        value: Any = raw
    elif mode == "json":
        if not isinstance(raw, str):
            raise EditError("JSON text is needed.")
        value = parse_json(raw)
    elif mode == "text":
        if not isinstance(raw, str):
            raise EditError("Text is needed.")
        if expected in ("integer", "number"):
            value = parse_number(raw, integer=expected == "integer")
        elif expected == "boolean":
            low = raw.strip().lower()
            if low not in ("true", "false"):
                raise EditError("Use true or false.")
            value = low == "true"
        elif expected in (None, "string", "null"):
            value = raw
        else:
            raise EditError(f"Edit this one as JSON ({expected}).")
    else:
        raise EditError(f"Unknown input mode “{_short(str(mode))}”.")
    if expected is not None:
        value = coerce_to_type(value, expected, default)
    return value


# -- paths --------------------------------------------------------------------------------------
def check_path(path: Sequence[Any]) -> list[PathItem]:
    out: list[PathItem] = []
    for item in path:
        if isinstance(item, bool) or not isinstance(item, str | int):
            raise EditError("Bad path in the setting.")
        out.append(item)
    return out


def value_at(root: Any, path: Sequence[PathItem]) -> Any:
    node: Any = root
    for item in path:
        if (isinstance(node, dict) and isinstance(item, str) and item in node) or (
            isinstance(node, list) and isinstance(item, int) and 0 <= item < len(node)
        ):
            node = node[item]  # pyright: ignore[reportCallIssue, reportArgumentType]
        else:
            raise EditError("That element no longer exists.")
    return node


def apply_edit(
    base: Any,
    path: Sequence[PathItem],
    op: str,
    value: Any = None,
    name: PathItem | None = None,
) -> Any:
    """A copy of ``base`` with one change: ``set`` (replace the element at ``path``; an empty
    path replaces everything), ``add`` (to the object / array at ``path``: key ``name`` of an
    object, which must be new; an array item appended, or inserted before index ``name``) or
    ``remove`` (the element at ``path``: a key or an array item)."""
    path = check_path(path)
    root = copy.deepcopy(base)
    if op == "set":
        if not path:
            return copy.deepcopy(value)
        parent = value_at(root, path[:-1])
        value_at(parent, path[-1:])  # it must exist
        parent[path[-1]] = copy.deepcopy(value)
        return root
    if op == "add":
        container = value_at(root, path)
        if isinstance(container, dict):
            if not isinstance(name, str) or not name:
                raise EditError("A key is needed.")
            if name in container:
                raise EditError(f"The key “{_short(name)}” exists already.")
            container[name] = copy.deepcopy(value)
        elif isinstance(container, list):
            if name is None or name == "":
                container.append(copy.deepcopy(value))
            else:
                if isinstance(name, bool) or not isinstance(name, int):
                    raise EditError("An index is needed.")
                if not 0 <= name <= len(container):
                    raise EditError("The index is out of range.")
                container.insert(name, copy.deepcopy(value))
        else:
            raise EditError("Items can only be added to an object or an array.")
        return root
    if op == "remove":
        if not path:
            raise EditError("Use Reset to remove the whole setting.")
        parent = value_at(root, path[:-1])
        value_at(parent, path[-1:])
        del parent[path[-1]]
        return root
    raise EditError(f"Unknown edit “{_short(str(op))}”.")


# -- layers -------------------------------------------------------------------------------------
def scope_view(layers: Any, entry: Entry | None, scope: str) -> dict[str, Any]:
    """What the tree shows for ``scope``: ``set`` (the scope's own file sets the key),
    ``value`` (that value when set, else the one the scope inherits), ``origin`` (where
    ``value`` comes from: the scope itself, ``user`` or ``default``) and, only when the
    effective value (all layers) differs, ``effective`` + ``effective_from``."""
    has_user = bool(getattr(layers, "has_user", False))
    has_project = bool(getattr(layers, "has_project", False))
    default = getattr(layers, "default", None)
    if not getattr(layers, "has_default", False) and entry is not None:
        default = entry.default
    own_set = has_project if scope == "project" else has_user
    if own_set:
        value, origin = getattr(layers, scope), scope
    elif scope == "project" and has_user:
        value, origin = layers.user, "user"
    else:
        value, origin = default, "default"
    view: dict[str, Any] = {"set": own_set, "value": copy.deepcopy(value), "origin": origin}
    effective_from = "project" if has_project else "user" if has_user else "default"
    effective = layers.value if (has_project or has_user) else default
    if effective_from != origin and effective != value:
        view["effective"] = copy.deepcopy(effective)
        view["effective_from"] = effective_from
    return view


def layers_payload(layers: Any, entry: Entry | None) -> dict[str, Any]:
    return {scope: scope_view(layers, entry, scope) for scope in SCOPES}


# -- an edit request ----------------------------------------------------------------------------
@dataclass(frozen=True)
class Write:
    """What to do to the file of a scope: set the whole setting to ``value``, or unset it."""

    unset: bool = False
    value: Any = None


def plan_write(entry: Entry | None, base: Any, request: Mapping[str, Any]) -> Write:
    """Turn the page's edit request into a write. ``base`` is the value the edit starts
    from (:func:`scope_view`'s ``value``: the scope's, else the inherited one).

    ``op``: ``reset`` (unset), ``restore`` (undo: ``snapshot`` = ``{set, value}``), ``set``,
    ``add``, ``remove`` (with ``path`` into the setting, ``mode`` / ``raw`` / ``name``).
    Raises :class:`EditError`."""
    if entry is None:
        raise EditError("This is not a setting of the editor.")
    op = request.get("op")
    if op == "reset":
        return Write(unset=True)
    if op == "restore":
        snap = request.get("snapshot")
        if not isinstance(snap, Mapping):
            raise EditError("Nothing to restore.")
        if not snap.get("set"):
            return Write(unset=True)
        return Write(value=coerce_to_type(snap.get("value"), entry.type, entry.default))
    raw_path = request.get("path") or []
    if not isinstance(raw_path, list):
        raise EditError("Bad path in the setting.")
    path = check_path(raw_path)
    mode = request.get("mode", "text")
    if op == "remove":
        new = apply_edit(base, path, "remove")
    elif op == "add":
        container = value_at(base, path)
        name = request.get("name")
        if isinstance(container, list) and isinstance(name, str) and name.strip():
            if not name.strip().isdigit():
                raise EditError("An index is a whole number.")
            name = int(name)
        value = parse_value(request.get("raw"), "json", None)
        new = apply_edit(base, path, "add", value, name)
    elif op == "set":
        if not path:
            new = parse_value(request.get("raw"), mode, entry.type, entry.default)
        else:
            current = value_at(base, path)
            if mode == "json":
                value = parse_value(request.get("raw"), "json", None)
            else:
                value = parse_value(request.get("raw"), mode, json_type(current))
            new = apply_edit(base, path, "set", value)
    else:
        raise EditError(f"Unknown edit “{_short(str(op))}”.")
    return Write(value=coerce_to_type(new, entry.type, entry.default))
