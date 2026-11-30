// Pure helpers of the 3D page (no DOM, no three-cad-viewer): tree paths, picks, selections,
// display styles, exact measurements, the pick info. Tested under node
// (tests/ocp_cad_preview/js/test_viewer_logic.mjs).
//
// Paths: the backend names objects as the viewer's tree does ("/Group/<name>",
// "/Group/<name>/<part>", components "/Group/<name>/faces/faces_7"). The inspector's extra
// shapes have a root of their own ("/__inspect__/<frame>_<item>"); the viewer has one tree, so
// the page adds them under the model's root and maps their paths here.

export const MODES = ["shaded", "wireframe", "transparent", "hidden"];
export const INSPECT = "/__inspect__";
const COMPONENT = /\/(faces|edges|vertices|solids)\/\1_(\d+)$/;

/** Whether `model` is three-cad-viewer's instanced format ({instances, shapes}). */
export function isInstanced(model) {
  return !!model && Array.isArray(model.instances) && typeof model.shapes === "object";
}

/** The shapes tree of a model (either format). */
export function treeOf(model) {
  return isInstanced(model) ? model.shapes : model;
}

/** The model's root id ("/Group"), or "" when the model has none. */
export function rootOf(model) {
  const tree = treeOf(model);
  return tree && typeof tree.id === "string" && tree.id !== "/" ? tree.id : "";
}

/** A backend path as the viewer's tree path (the inspector's shapes sit under the root). */
export function toViewer(root, path) {
  if (typeof path !== "string") return path;
  if (root && (path === INSPECT || path.startsWith(INSPECT + "/"))) return root + path;
  return path;
}

/** A viewer tree path as the backend's path. */
export function fromViewer(root, path) {
  if (typeof path !== "string" || !root) return path;
  const inspect = root + INSPECT;
  if (path === inspect || path.startsWith(inspect + "/")) return path.slice(root.length);
  return path;
}

/** The object a component path belongs to ("/box/faces/faces_3" → "/box"). */
export function objectOf(component) {
  return typeof component === "string" ? component.replace(COMPONENT, "") : component;
}

/** Whether a path names a face / edge / vertex (not a whole object). */
export function isComponent(path) {
  const m = typeof path === "string" ? COMPONENT.exec(path) : null;
  return m !== null && m[1] !== "solids";
}

/** Every leaf (a part with a shape) of a model, as viewer paths, in tree order. */
export function leafPaths(model) {
  const out = [];
  const walk = (node) => {
    if (!node || typeof node !== "object") return;
    if (Array.isArray(node.parts) && node.parts.length) {
      node.parts.forEach(walk);
    } else if (typeof node.id === "string") {
      out.push(node.id);
    }
  };
  const tree = treeOf(model);
  if (tree && Array.isArray(tree.parts)) tree.parts.forEach(walk);
  return out;
}

/**
 * A viewer `lastPick` notification as a pick for the shim:
 * {path, component, object, point} with backend paths; `object` = the pick names a whole
 * object (a click in the viewer's tree, or a double click with the "solid" filter).
 */
export function classifyPick(root, pick) {
  if (!pick || typeof pick.path !== "string" || typeof pick.name !== "string") return null;
  const leaf = `${pick.path}/${pick.name}`;
  const component = typeof pick.component === "string" ? pick.component : leaf;
  const object = component === leaf || !isComponent(component);
  return {
    path: fromViewer(root, leaf),
    component: fromViewer(root, object ? leaf : component),
    object,
    point: Array.isArray(pick.point) ? pick.point : null,
  };
}

/** The select tool's `selected` notification ({"/box/edges": [3, 5]}) as picks. */
export function selectionPicks(root, selected) {
  const picks = [];
  if (!selected || typeof selected !== "object") return picks;
  for (const [key, indices] of Object.entries(selected)) {
    const slash = key.lastIndexOf("/");
    const kind = key.slice(slash + 1);
    const object = key.slice(0, slash);
    for (const i of Array.isArray(indices) ? indices : []) {
      const component = kind === "solids" ? object : `${key}/${kind}_${i}`;
      picks.push({ path: fromViewer(root, object), component: fromViewer(root, component) });
    }
  }
  return picks;
}

/** The measure tools' `selectedShapeIDs` ([...ids, shift]) as picks + the centre flag. */
export function measurePicks(root, ids) {
  if (!Array.isArray(ids)) return { picks: [], center: false };
  const center = ids.length > 0 && typeof ids[ids.length - 1] === "boolean" ? ids.at(-1) : false;
  const picks = ids
    .filter((id) => typeof id === "string")
    .map((id) => ({ path: fromViewer(root, objectOf(id)), component: fromViewer(root, id) }));
  return { picks, center };
}

/**
 * What the viewer shows for the user's display choices.
 * styles: {path: {mode, color, alpha}}; override: null | "shaded" | "wireframe" |
 * "transparent"; removed: [path]. Returns {colors: {viewerPath: {color, alpha}} (needs a
 * new render when it changes), states: {viewerPath: [faces, edges]}, transparent: bool}.
 */
export function displayPlan(model, styles, override, removed, transparency, defaultMode) {
  const root = rootOf(model);
  const leaves = leafPaths(model);
  const gone = new Set((removed || []).map((p) => toViewer(root, p)));
  const byViewer = {};
  for (const [path, style] of Object.entries(styles || {})) {
    byViewer[toViewer(root, path)] = style || {};
  }
  const styleOf = (leaf) => {
    // a leaf takes its own style, else its nearest styled parent's
    let p = leaf;
    while (p) {
      if (byViewer[p]) return byViewer[p];
      const cut = p.lastIndexOf("/");
      if (cut <= 0) break;
      p = p.slice(0, cut);
    }
    return {};
  };
  const removedLeaf = (leaf) => [...gone].some((g) => leaf === g || leaf.startsWith(g + "/"));
  const colors = {};
  const states = {};
  const base = MODES.includes(defaultMode) ? defaultMode : "shaded";
  for (const leaf of leaves) {
    const style = styleOf(leaf);
    let mode = style.mode && MODES.includes(style.mode) ? style.mode : base;
    if (removedLeaf(leaf)) mode = "hidden";
    else if (override && mode !== "hidden") mode = override;
    states[leaf] = mode === "hidden" ? [0, 0] : mode === "wireframe" ? [0, 1] : [1, 1];
    const c = {};
    if (style.color) c.color = style.color;
    if (mode === "transparent" && override !== "transparent") c.alpha = transparency;
    else if (typeof style.alpha === "number") c.alpha = style.alpha;
    if (Object.keys(c).length) colors[leaf] = c;
  }
  return { colors, states, transparent: override === "transparent" };
}

/** A copy of `model` with the colours / alphas of a display plan applied. */
export function styledModel(model, colors) {
  if (!model || !colors || !Object.keys(colors).length) return model;
  const copy = (node) => {
    const out = { ...node };
    if (Array.isArray(node.parts)) out.parts = node.parts.map(copy);
    const c = typeof node.id === "string" ? colors[node.id] : undefined;
    if (c) {
      if (c.color) out.color = c.color;
      if (typeof c.alpha === "number") out.alpha = c.alpha;
    }
    return out;
  };
  return isInstanced(model) ? { ...model, shapes: copy(model.shapes) } : copy(model);
}

const num = (v) => typeof v === "number" && Number.isFinite(v);
const vec = (v) => Array.isArray(v) && v.length === 3 && v.every(num);

/** A bounding box of the backend ({min, max} or {xmin … zmax}) as the viewer shows one. */
export function viewerBox(bb) {
  let min = null;
  let max = null;
  if (bb && vec(bb.min) && vec(bb.max)) {
    min = bb.min;
    max = bb.max;
  } else if (bb && ["xmin", "ymin", "zmin", "xmax", "ymax", "zmax"].every((k) => num(bb[k]))) {
    min = [bb.xmin, bb.ymin, bb.zmin];
    max = [bb.xmax, bb.ymax, bb.zmax];
  }
  if (!min) return null;
  return {
    min,
    max,
    center: min.map((v, i) => (v + max[i]) / 2),
    size: min.map((v, i) => max[i] - v),
  };
}

/**
 * The viewer's measurement response (computed from the mesh) with the backend's exact
 * values (`measure`: {distance, min_points, angle_deg, center_distance, area, length,
 * volume, bbox}). Keeps the layout, replaces the numbers, drops the "mesh based" mark.
 */
export function exactResponse(meshResponse, exact, center) {
  if (!meshResponse || !exact || typeof exact !== "object") return null;
  const out = { ...meshResponse, meshBased: false };
  const result = Array.isArray(meshResponse.result)
    ? meshResponse.result.map((entry) => ({ ...entry }))
    : [];
  const set = (key, value) => {
    for (const entry of result) {
      if (key in entry) {
        entry[key] = value;
        return true;
      }
    }
    return false;
  };
  if (num(exact.area)) set("area", exact.area);
  if (num(exact.length)) set("length", exact.length);
  if (num(exact.volume)) set("volume", exact.volume);
  if (num(exact.angle_deg)) set("angle", exact.angle_deg);
  const box = viewerBox(exact.bbox);
  if (box) set("bb", box);
  const distance = center ? exact.center_distance : exact.distance;
  if (num(distance)) set("distance", distance);
  const pts = exact.min_points;
  if (!center && Array.isArray(pts) && pts.length === 2 && vec(pts[0]) && vec(pts[1])) {
    set("point 1", pts[0]);
    set("point 2", pts[1]);
    set(
      "⇒ X | Y | Z",
      pts[0].map((v, i) => Math.abs(pts[1][i] - v)),
    );
    out.refpoint1 = pts[0];
    out.refpoint2 = pts[1];
  }
  out.result = result;
  return out;
}

const fmt = (v) => (num(v) ? Number(v.toPrecision(6)).toString() : "");
const fmtVec = (v) => (vec(v) ? `(${v.map(fmt).join(", ")})` : "");

/** The rows of the pick info panel: one block per picked item, the hints, the index form. */
export function pickRows(info) {
  const items = Array.isArray(info?.items) ? info.items : [];
  const blocks = items.map((it) => {
    const rows = [];
    const kind = [it.kind, it.geom_type].filter(Boolean).join(" · ");
    if (kind) rows.push(["", kind]);
    if (vec(it.center)) rows.push(["centre", fmtVec(it.center)]);
    for (const key of ["normal", "axis"]) {
      const v = it[key];
      if (vec(v)) rows.push([key, fmtVec(v)]);
      else if (v && vec(v.direction)) {
        rows.push([key, vec(v.origin) ? `${fmtVec(v.direction)} at ${fmtVec(v.origin)}` : fmtVec(v.direction)]);
      }
    }
    if (num(it.radius)) rows.push(["radius", fmt(it.radius)]);
    if (num(it.size)) {
      const label =
        { face: "area", edge: "length", solid: "volume", object: "volume" }[it.kind] || "size";
      rows.push([label, fmt(it.size)]);
    }
    const box = viewerBox(it.bbox);
    if (box) rows.push(["size xyz", fmtVec(box.size)]);
    return { path: it.path || "", index: it.index, rows };
  });
  const hints = (Array.isArray(info?.hints) ? info.hints : [])
    .filter((h) => h && typeof h.code === "string" && h.code)
    .map((h) => ({ code: h.code, library: h.library || "", count: h.count }));
  const indexForm = typeof info?.index_form === "string" ? info.index_form : "";
  return { blocks, hints, indexForm };
}

/** Camera fields of a notification worth keeping (u3k.setState). */
export const CAMERA_KEYS = ["position", "quaternion", "target", "zoom"];

/** A camera as viewer options, or null when it is incomplete. */
export function cameraOptions(camera) {
  if (!camera || typeof camera !== "object") return null;
  const { position, quaternion, target, zoom } = camera;
  if (!vec(position) || !vec(target) || !num(zoom)) return null;
  if (!(Array.isArray(quaternion) && quaternion.length === 4 && quaternion.every(num))) return null;
  return { position, quaternion, target, zoom };
}
