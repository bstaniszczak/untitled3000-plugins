// The Objects pane: what the last run shows, as a tree (assembly parts under their
// assembly). Per object: display mode, colour, alpha, "only this", export; a click selects
// it in 3D and jumps to its show_object line.
// From the plugin: objects {title, objects, override, selected, status}, selected {path}.
// To the plugin: hello, select {path, jump}, style {path, style}, only {path}, show_all,
// override {mode}, clear {path?}, export {paths}, action {action}.

import { bridge, el, fill } from "./dom.js";

const bar = document.getElementById("bar");
const main = document.getElementById("main");
const MODES = [
  ["default", "default"],
  ["shaded", "shaded"],
  ["wireframe", "wireframe"],
  ["transparent", "transparent"],
  ["hidden", "hidden"],
];
let data = { objects: [], override: null, selected: null, title: "" };
let picked = new Set(); // rows chosen for "Export selected"

const post = (msg) => bridge.post(msg);

function select(path, additive) {
  if (additive) {
    if (picked.has(path)) picked.delete(path);
    else picked.add(path);
  } else {
    picked = new Set([path]);
  }
  data.selected = path;
  post({ kind: "select", path, jump: true });
  render();
}

function toolbar() {
  const override = el(
    "select",
    {
      title: "Display mode of every object (overrides the per-object modes)",
      onchange: (e) => post({ kind: "override", mode: e.target.value || null }),
    },
    el("option", { value: "" }, "per object"),
    el("option", { value: "shaded" }, "all shaded"),
    el("option", { value: "wireframe" }, "all wireframe"),
    el("option", { value: "transparent" }, "all transparent"),
  );
  override.value = data.override || "";
  const current = data.selected;
  fill(
    bar,
    el("span", { class: "title", title: data.title }, data.title || "No CAD tab"),
    override,
    el("button", { title: "Show every object again", onclick: () => post({ kind: "show_all" }) },
      "Show all"),
    el("button", {
      title: "Axes in 3D (again: at the origin / at the object centre)",
      onclick: () => post({ kind: "action", action: "toggle_axes" }),
    }, "Axes"),
    el("button", {
      title: "Remove the selected object from the view until the next run",
      disabled: !current,
      onclick: () => current && post({ kind: "clear", path: current }),
    }, "Clear current"),
    el("button", {
      title: "Remove every object from the view until the next run",
      onclick: () => post({ kind: "clear" }),
    }, "Clear all"),
    el("button", {
      title: "Export the selected objects (Ctrl+click selects several; none: all)",
      onclick: () => post({ kind: "export", paths: [...picked] }),
    }, "Export…"),
  );
}

function row(o, depth) {
  const mode = el(
    "select",
    {
      title: "Display mode",
      onclick: (e) => e.stopPropagation(),
      onchange: (e) => post({ kind: "style", path: o.path, style: { mode: e.target.value } }),
    },
    MODES.map(([v, label]) => el("option", { value: v }, label)),
  );
  mode.value = o.mode || "default";
  const color = el("input", {
    type: "color",
    title: "Colour",
    value: /^#[0-9a-f]{6}$/i.test(o.color || "") ? o.color : "#e8b024",
    onclick: (e) => e.stopPropagation(),
    onchange: (e) => post({ kind: "style", path: o.path, style: { color: e.target.value } }),
  });
  const alpha = el("input", {
    type: "range",
    min: "0.05",
    max: "1",
    step: "0.05",
    title: "Alpha (opacity)",
    value: String(typeof o.alpha === "number" ? o.alpha : 1),
    onclick: (e) => e.stopPropagation(),
    onchange: (e) =>
      post({ kind: "style", path: o.path, style: { alpha: Number(e.target.value) } }),
  });
  const classes = ["row"];
  if (o.path === data.selected || picked.has(o.path)) classes.push("selected");
  return el(
    "div",
    {
      class: classes.join(" "),
      title: `${o.path}${o.line ? ` — line ${o.line}` : ""}`,
      onclick: (e) => select(o.path, e.ctrlKey || e.metaKey),
    },
    el("span", { style: { width: `${depth * 12}px`, flex: "0 0 auto" } }),
    el("span", {
      class: `name${o.stale ? " stale" : ""}`,
      title: o.local ? "A local of the frame the debugger stopped in" : undefined,
    }, o.name, o.local ? " (debug: local)" : o.debug ? " (debug)" : ""),
    el("span", { class: "kind" }, (o.kind || "").split(".").at(-1)),
    mode,
    color,
    alpha,
    el("button", {
      class: "small",
      title: "Show only this object",
      onclick: (e) => {
        e.stopPropagation();
        post({ kind: "only", path: o.path });
      },
    }, "only"),
    el("button", {
      class: "small",
      title: "Reset its mode, colour and alpha",
      onclick: (e) => {
        e.stopPropagation();
        post({ kind: "style", path: o.path, style: { reset: true } });
      },
    }, "reset"),
  );
}

function render() {
  toolbar();
  const objects = data.objects || [];
  if (!objects.length) {
    fill(main, el("div", { class: "empty" },
      data.status === "running" ? "Running…" : "Nothing shown yet: run a CadQuery / build123d script."));
    return;
  }
  const byParent = new Map();
  for (const o of objects) {
    const key = o.parent || "";
    if (!byParent.has(key)) byParent.set(key, []);
    byParent.get(key).push(o);
  }
  const known = new Set(objects.map((o) => o.path));
  const rows = [];
  const walk = (parent, depth) => {
    for (const o of byParent.get(parent) || []) {
      rows.push(row(o, depth));
      walk(o.path, depth + 1);
    }
  };
  walk("", 0);
  // objects whose parent is not listed (cleared) stay reachable
  for (const o of objects) {
    if (o.parent && !known.has(o.parent)) rows.push(row(o, 0));
  }
  fill(main, rows);
}

bridge.onMessage((msg) => {
  if (msg?.kind === "objects") {
    const keep = new Set((msg.objects || []).map((o) => o.path));
    picked = new Set([...picked].filter((p) => keep.has(p)));
    data = msg;
    render();
  } else if (msg?.kind === "selected") {
    data.selected = msg.path;
    picked = new Set([msg.path]);
    render();
  }
});
render();
post({ kind: "hello" });
