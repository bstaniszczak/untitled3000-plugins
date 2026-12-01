"""Mermaid text for the model diagram (``erDiagram``) and the migration graph (``flowchart``),
from the backend's ``models`` / ``migrations`` results (pure, standard library only).
``nodes`` maps each diagram id to the file and line it stands for, so the page can open
it on a click."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

_NOT_WORD = re.compile(r"[^A-Za-z0-9_]")


@dataclass
class Diagram:
    title: str
    text: str
    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    size: int = 0  # entities / migrations drawn


def node_id(prefix: str, label: str) -> str:
    return prefix + _NOT_WORD.sub("_", label)


def _ident(text: str) -> str:
    """A Mermaid attribute type / name: letters, digits, ``_`` (and not a digit first)."""
    out = _NOT_WORD.sub("_", text) or "_"
    return out if not out[0].isdigit() else "_" + out


def _quote(text: str) -> str:
    """Text for ``"…"`` in Mermaid (no double quotes, no line breaks)."""
    return text.replace('"', "'").replace("\n", " ")


def all_models(apps: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {m["label"]: m for a in apps for m in a.get("models", []) if not m.get("abstract")}


# == models =======================================================================================
def er_diagram(apps: Iterable[Mapping[str, Any]], app_label: str | None) -> Diagram:
    """The models of ``app_label`` (all apps for None) with their fields, and the models
    of other apps they point to (without fields)."""
    apps = list(apps)
    models = all_models(apps)
    focus = [
        m
        for a in apps
        if app_label is None or a["label"] == app_label
        for m in a.get("models", [])
        if not m.get("abstract")
    ]
    drawn = {m["label"] for m in focus}
    lines = ["erDiagram"]
    nodes: dict[str, dict[str, Any]] = {}
    stubs: dict[str, None] = {}
    rels: list[str] = []
    for m in focus:
        eid = node_id("e_", m["label"])
        nodes[eid] = {"file": m.get("file"), "line": m.get("line"), "label": m["label"]}
        lines.append(f'  {eid}["{_quote(m["label"])}"] {{')
        for f in m.get("fields", []):
            rel = f.get("relation")
            keys = []
            if f.get("pk"):
                keys.append("PK")
            if rel and rel.get("kind") in ("fk", "o2o"):
                keys.append("FK")
            if f.get("unique") and not f.get("pk"):
                keys.append("UK")
            comment = []
            if rel:
                comment.append(f"{rel.get('kind')} {rel.get('to')}")
            if f.get("null"):
                comment.append("null")
            line = f"    {_ident(str(f.get('type', '')))} {_ident(str(f.get('name', '')))}"
            if keys:
                line += " " + ", ".join(keys)
            if comment:
                line += f' "{_quote(", ".join(comment))}"'
            lines.append(line)
        lines.append("  }")
        for f in m.get("fields", []):
            rel = f.get("relation")
            if not rel or not rel.get("to") or rel.get("to") == "?":
                continue
            to = str(rel["to"])
            if to not in drawn:
                stubs[to] = None
            src, dst = eid, node_id("e_", to)
            label = _quote(str(f.get("name", "")))
            kind = rel.get("kind")
            null = bool(f.get("null"))
            if kind == "fk":
                rels.append(f'  {dst} {"|o" if null else "||"}--o{{ {src} : "{label}"')
            elif kind == "o2o":
                rels.append(f'  {dst} {"|o" if null else "||"}--o| {src} : "{label}"')
            elif kind == "m2m":
                if rel.get("auto_through", True) or not rel.get("through"):
                    rels.append(f'  {src} }}o--o{{ {dst} : "{label}"')
                else:
                    through = _quote(str(rel["through"]).rpartition(".")[2])
                    rels.append(f'  {src} }}o..o{{ {dst} : "{label} (through {through})"')
        if m.get("proxy") and m.get("proxy_for"):
            target = str(m["proxy_for"])
            if target not in drawn:
                stubs[target] = None
            rels.append(f'  {node_id("e_", target)} ||..|| {eid} : "proxy"')
    for label in stubs:
        sid = node_id("e_", label)
        other = models.get(label)
        nodes[sid] = {
            "file": other.get("file") if other else None,
            "line": other.get("line") if other else None,
            "label": label,
        }
        lines.append(f'  {sid}["{_quote(label)}"]')
    lines += rels
    title = f"Models of {app_label}" if app_label else "Models (all apps)"
    return Diagram(title, "\n".join(lines) + "\n", nodes, len(focus))


# == migrations ===================================================================================
def effective_applied(
    apps: Iterable[Mapping[str, Any]], applied: Collection[tuple[str, str]]
) -> set[tuple[str, str]]:
    """The migrations that count as applied, like Django: those recorded, the ones a
    recorded squashed migration replaces, and a squashed migration whose replaced
    migrations are all recorded."""
    out = {(str(a), str(n)) for a, n in applied}
    for a in apps:
        for m in a.get("migrations", []):
            key = (str(m["app"]), str(m["name"]))
            replaces = [(str(r[0]), str(r[1])) for r in m.get("replaces") or []]
            if not replaces:
                continue
            if key in out:
                out.update(replaces)
            elif all(r in out for r in replaces):
                out.add(key)
    return out


def migration_graph(
    apps: Iterable[Mapping[str, Any]],
    app_label: str,
    applied: Collection[tuple[str, str]] | None = None,
) -> Diagram:
    """The migrations of one app, oldest at the top: an arrow from each dependency to the
    migration that needs it, dashed arrows from a squashed migration to those it
    replaces; dependencies in other apps as grey boxes. With ``applied``: applied ones
    green, the others orange."""
    apps = list(apps)
    mine = next((a.get("migrations", []) for a in apps if a.get("label") == app_label), [])
    by_key = {(str(m["app"]), str(m["name"])): m for a in apps for m in a.get("migrations", [])}
    done = effective_applied(apps, applied) if applied is not None else None
    lines = ["flowchart TB"]
    nodes: dict[str, dict[str, Any]] = {}
    classes: dict[str, list[str]] = {"applied": [], "pending": [], "squashed": [], "external": []}
    external: dict[tuple[str, str], None] = {}
    edges: list[str] = []
    for m in mine:
        key = (str(m["app"]), str(m["name"]))
        nid = node_id("m_", f"{key[0]}__{key[1]}")
        label = key[1]
        if m.get("replaces"):
            label += f" (squashes {len(m['replaces'])})"
            classes["squashed"].append(nid)
        lines.append(f'  {nid}["{_quote(label)}"]')
        nodes[nid] = {"file": m.get("file"), "line": m.get("line"), "label": f"{key[0]}.{key[1]}"}
        if done is not None:
            classes["applied" if key in done else "pending"].append(nid)
        for p in m.get("parents", []):
            pkey = (str(p[0]), str(p[1]))
            pid = node_id("m_", f"{pkey[0]}__{pkey[1]}")
            if pkey[0] != app_label:
                external[pkey] = None
            edges.append(f"  {pid} --> {nid}")
        for r in m.get("replaces") or []:
            rid = node_id("m_", f"{r[0]}__{r[1]}")
            edges.append(f"  {nid} -. replaces .-> {rid}")
    for key in external:
        eid = node_id("m_", f"{key[0]}__{key[1]}")
        lines.append(f'  {eid}["{_quote(f"{key[0]}: {key[1]}")}"]')
        classes["external"].append(eid)
        other = by_key.get(key)
        nodes[eid] = {
            "file": other.get("file") if other else None,
            "line": other.get("line") if other else None,
            "label": f"{key[0]}.{key[1]}",
        }
    lines += edges
    lines += [
        "  classDef applied fill:#2e7d32,stroke:#1b5e20,color:#ffffff",
        "  classDef pending fill:#ef6c00,stroke:#e65100,color:#ffffff",
        "  classDef squashed stroke-dasharray:5 3,stroke-width:2px",
        "  classDef external fill:#9e9e9e,stroke:#616161,color:#ffffff",
    ]
    for cls, ids in classes.items():
        if ids:
            lines.append(f"  class {','.join(ids)} {cls}")
    title = f"Migrations of {app_label}" + ("" if applied is None else " (applied state)")
    return Diagram(title, "\n".join(lines) + "\n", nodes, len(mine))


def pending(
    apps: Iterable[Mapping[str, Any]], applied: Collection[tuple[str, str]]
) -> dict[str, list[str]]:
    """``{app: [names of migrations not applied]}``. A squashed migration whose replaced
    migrations are all on disk is not listed itself (they count instead, as in Django)."""
    apps = list(apps)
    done = effective_applied(apps, applied)
    out: dict[str, list[str]] = {}
    for a in apps:
        items = list(a.get("migrations", []))
        on_disk = {(str(m["app"]), str(m["name"])) for m in items}
        names = []
        for m in items:
            key = (str(m["app"]), str(m["name"]))
            replaces = [(str(r[0]), str(r[1])) for r in m.get("replaces") or []]
            if replaces and all(r in on_disk for r in replaces):
                continue
            if key not in done:
                names.append(key[1])
        if names:
            out[str(a["label"])] = names
    return out
