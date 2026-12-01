"""The shown objects → three-cad-viewer ``shapes`` data (the vendored ocp_tessellate), and
the way back: a picked component (``/Group/base/faces/faces_7``) → the B-rep sub-shape.

Every object of a run lives under the root group ``/Group`` (three-cad-viewer's tree needs
one root node): ``/Group/<name>``, ``/Group/<name>/<part>`` for assembly parts. Face, edge
and vertex numbers follow ``TopExp.MapShapes`` of the object's shape (ocp_tessellate's
order), so ``faces_7`` is the 8th face of that map.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import libs, vendored
from .runner import Shown, type_name

ROOT = "Group"
INSPECT_ROOT = "__inspect__"

_MODULES = (
    "ocp_tessellate",
    "ocp_tessellate.convert",
    "ocp_tessellate.cad_objects",
    "ocp_tessellate.utils",
    "ocp_tessellate.ocp_utils.topology",
)

_COMPONENT = re.compile(
    r"^(?P<path>.*?)(?:/(?:faces|edges|vertices))?/(?P<kind>faces|edges|vertices)_(?P<index>\d+)$"
)
_KINDS = {"faces": "face", "edges": "edge", "vertices": "vertex"}


def ot() -> dict[str, Any]:
    """The vendored ocp_tessellate modules."""
    return vendored.load(*_MODULES)


@dataclass
class Leaf:
    """A drawn object of the viewer: a solid / face / shell instance or a list of edges /
    vertices, with its accumulated location."""

    id: str
    type: str  # "shapes" | "edges" | "vertices"
    subtype: str | None
    shape: Any  # TopoDS_Shape (located-less instance) or a list of them
    loc: Any
    top: str  # the path of the shown object it belongs to
    _subs: dict[str, list[Any]] = field(default_factory=dict)

    def world(self) -> Any:
        """The leaf's whole shape where the viewer draws it."""
        from . import geometry

        if isinstance(self.shape, list):
            return make_compound([geometry.placed(s, self.loc) for s in self.shape])
        return geometry.placed(self.shape, self.loc)

    def subs(self, kind: str) -> list[Any]:
        """The leaf's faces / edges / vertices in the viewer's numbering, placed."""
        from . import geometry

        if kind not in self._subs:
            if isinstance(self.shape, list):
                items = [geometry.placed(s, self.loc) for s in self.shape]
                if kind != {"edges": "edge", "vertices": "vertex"}.get(self.type):
                    items = [s for whole in items for s in _sub_shapes(whole, kind)]
            else:
                items = _sub_shapes(self.world(), kind)
            self._subs[kind] = items
        return self._subs[kind]


def make_compound(shapes: list[Any]) -> Any:
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    comp = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(comp)
    for s in shapes:
        builder.Add(comp, s)
    return comp


def _sub_shapes(shape: Any, kind: str) -> list[Any]:
    topology = ot()["ocp_tessellate.ocp_utils.topology"]
    if kind == "face":
        return list(topology.get_faces(shape))
    if kind == "edge":
        return list(topology.get_edges(shape))
    return list(topology.get_vertices(shape))


@dataclass
class Model:
    """A tessellated set of objects."""

    data: dict[str, Any] | None  # {"instances", "shapes"} (base64 buffers), JSON-ready
    leaves: dict[str, Leaf]
    nodes: list[dict[str, Any]]  # the shapes tree's nodes in order: {id, parent, node}
    tops: dict[str, Shown]  # top-level path → the shown object
    errors: list[str]


def _jsonable(value: Any) -> Any:
    """Plain JSON values (numpy scalars and tuples converted)."""
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, bool)) or value is None:
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    item = getattr(value, "item", None)
    if callable(item):
        return _jsonable(item())
    return str(value)


def _color(value: Any) -> Any:
    """A color as ocp_tessellate takes it (a CadQuery / build123d Color as a tuple)."""
    if value is None or isinstance(value, (str, tuple, list)):
        return value
    for attr in ("toTuple", "to_tuple"):
        fn: Any = getattr(value, attr, None)
        if callable(fn):
            result: Any = fn()
            return tuple(result)
    seq: Any = value
    try:
        return tuple(seq)
    except TypeError:
        return str(value)


def color_hex(value: Any) -> tuple[str | None, float | None]:
    """``("#rrggbb", alpha)`` of any color the script gave (None when unreadable)."""
    if value is None:
        return None, None
    utils = ot()["ocp_tessellate.utils"]
    try:
        c = utils.Color(_color(value))
    except Exception:
        return None, None
    return f"#{c.r:02x}{c.g:02x}{c.b:02x}", float(c.a)


def _convert_one(shown: Shown, settings: dict[str, Any]) -> tuple[Any, list[Any]]:
    convert = ot()["ocp_tessellate.convert"]
    cad_objects = ot()["ocp_tessellate.cad_objects"]
    color = _color(shown.color)
    alpha = shown.alpha
    if alpha is None and settings.get("default_alpha") is not None:
        alpha = float(settings["default_alpha"])
    kwargs: dict[str, Any] = {}
    if settings.get("default_color"):
        kwargs["default_color"] = settings["default_color"]
    group, instances = convert.to_ocpgroup(
        shown.obj,
        names=[shown.name],
        colors=[color],
        alphas=[alpha],
        show_locals=False,
        **kwargs,
    )
    # a single drawable comes back wrapped in a group "Group"; a container is the group
    if (
        isinstance(group, cad_objects.OcpGroup)
        and group.name == "Group"
        and len(group.objects) == 1
        and group.objects[0].name == shown.name
        and (group.loc is None or group.loc.is_identity())
    ):
        node = group.objects[0]
    else:
        node = group
    node.name = shown.name
    return node, instances


def build(
    shown: list[Shown],
    settings: dict[str, Any],
    *,
    root: str = ROOT,
    log: Any = None,
) -> Model:
    """Tessellate ``shown`` under the root group ``root``. An object that cannot be
    converted is skipped (``Model.errors``, also passed to ``log``)."""
    mods = ot()
    convert = mods["ocp_tessellate.convert"]
    cad_objects = mods["ocp_tessellate.cad_objects"]
    utils = mods["ocp_tessellate.utils"]
    nodes: list[Any] = []
    instances: list[Any] = []
    tops: dict[str, Shown] = {}
    errors: list[str] = []
    for s in shown:
        try:
            node, inst = _convert_one(s, settings)
        except Exception as e:
            msg = f"cannot show {s.name} ({type_name(s.obj)}): {type(e).__name__}: {e}"
            errors.append(msg)
            if log is not None:
                log("error", msg)
            continue
        cad_objects.OcpInstancesGroup(inst, node).apply_offset(len(instances))
        instances.extend(inst)
        nodes.append(node)
        tops[f"/{root}/{s.name}"] = s
    if not nodes:
        return Model(None, {}, [], {}, errors)
    group = cad_objects.OcpGroup(nodes, name=root)
    kwargs = {
        k: float(settings[k])
        for k in ("deviation", "angular_tolerance")
        if settings.get(k) is not None
    }
    meshed, shapes, mapping = convert.tessellate_group(group, instances, kwargs)
    leaves: dict[str, Leaf] = {}
    tree: list[dict[str, Any]] = []
    _walk(shapes, mapping, None, None, leaves, tree)
    data = _jsonable(utils.numpy_to_buffer_json({"instances": meshed, "shapes": shapes}))
    return Model(data, leaves, tree, tops, errors)


def _walk(
    shapes: dict[str, Any],
    mapping: dict[str, Any],
    parent: str | None,
    top: str | None,
    leaves: dict[str, Leaf],
    tree: list[dict[str, Any]],
) -> None:
    for part, mpart in zip(shapes.get("parts", []), mapping.get("parts", []), strict=True):
        pid = part["id"]
        this_top = top or pid
        tree.append({"id": pid, "parent": parent, "node": part, "top": this_top})
        if "parts" in part:
            _walk(part, mpart, pid, this_top, leaves, tree)
            continue
        shape = mpart["shape"]
        if isinstance(shape, dict):
            shape = shape.get("obj")
        if isinstance(shape, tuple):
            shape = list(shape)
        leaves[pid] = Leaf(
            pid, part.get("type", "shapes"), part.get("subtype"), shape, mpart.get("loc"), this_top
        )


def object_infos(model: Model) -> list[dict[str, Any]]:
    """``ObjectInfo`` records: each shown object, then its parts (assemblies), in tree
    order."""
    children: dict[str, list[str]] = {}
    for n in model.nodes:
        if n["parent"] is not None:
            children.setdefault(n["parent"], []).append(n["id"])
    out = []
    for n in model.nodes:
        node, pid = n["node"], n["id"]
        shown = model.tops.get(n["top"])
        is_top = n["parent"] is None
        color, alpha = None, None
        if "parts" not in node:
            color = node.get("color") if isinstance(node.get("color"), str) else None
            alpha = node.get("alpha")
            if alpha is None and color is not None:
                alpha = 1.0
        elif is_top and shown is not None:
            color, alpha = color_hex(shown.color)
            if shown.alpha is not None:
                alpha = shown.alpha
        edge_color = color_hex(shown.edge_color)[0] if (is_top and shown) else None
        if is_top and shown is not None:
            kind = type_name(shown.obj)
        elif "parts" in node:
            kind = "group"
        else:
            kind = node.get("subtype") or node.get("type") or "shape"
        out.append(
            {
                "path": pid,
                "name": node.get("name") or pid.rsplit("/", 1)[-1],
                "parent": n["parent"],
                "kind": kind,
                "file": shown.file if shown else None,
                "line": shown.line if shown else None,
                "color": color,
                "alpha": alpha,
                "edge_color": edge_color,
                "debug": bool(shown and (shown.debug or shown.local)),
                "local": bool(shown and shown.local),
                "children": children.get(pid, []),
            }
        )
    return out


@dataclass
class Picked:
    path: str  # the leaf / node the pick is on
    kind: str  # face | edge | vertex | object
    index: int | None
    shape: Any  # the placed TopoDS sub-shape (or whole object)
    leaf: Leaf | None


def resolve(model: Model, pick: dict[str, Any]) -> Picked:
    """A pick ``{path, component}`` → the placed B-rep shape. Raises ``LookupError``."""
    component = str(pick.get("component") or pick.get("path") or "")
    m = _COMPONENT.match(component)
    if m is not None:
        leaf = model.leaves.get(m.group("path"))
        if leaf is None:
            raise LookupError(f"no object {m.group('path')!r}")
        kind, index = _KINDS[m.group("kind")], int(m.group("index"))
        subs = leaf.subs(kind)
        if not 0 <= index < len(subs):
            raise LookupError(f"{component!r}: {leaf.id} has {len(subs)} {m.group('kind')}")
        return Picked(leaf.id, kind, index, subs[index], leaf)
    leaf = model.leaves.get(component)
    if leaf is not None:
        return Picked(leaf.id, "object", None, leaf.world(), leaf)
    # a group (an assembly or a container): all its leaves
    inner = [lf for lid, lf in model.leaves.items() if lid.startswith(component + "/")]
    if not inner:
        raise LookupError(f"no object {component!r}")
    compound = make_compound([lf.world() for lf in inner])
    return Picked(component, "object", None, compound, None)


def shown_object(model: Model, path: str) -> Shown | None:
    """The shown object of a top-level path, or the top-level object of a part's path."""
    for top, shown in model.tops.items():
        if path == top or path.startswith(top + "/"):
            return shown
    return None


def library_of_shown(shown: Shown | None) -> str | None:
    if shown is None:
        return None
    obj = shown.obj
    if isinstance(obj, (list, tuple)) and obj:
        obj = obj[0]
    return libs.library_of(obj)
