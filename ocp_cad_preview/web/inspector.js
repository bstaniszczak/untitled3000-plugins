// The Inspector pane: a CadQuery Workplane's stack (each step: its objects and plane) or a
// build123d ShapeList / builder. A click on a step or an object highlights it in 3D.
// From the plugin: context {title, ready}, frames {variable, frames | error | pending}.
// To the plugin: hello, inspect {variable}, inspect_caret, highlight {paths}, clear.

import { bridge, el, fill } from "./dom.js";

const bar = document.getElementById("bar");
const main = document.getElementById("main");
let context = { title: "", ready: false };
let result = null;
let chosen = null;

function toolbar() {
  const name = el("input", {
    type: "text",
    placeholder: "variable, e.g. result",
    value: result?.variable || "",
    onkeydown: (e) => {
      if (e.key === "Enter") bridge.post({ kind: "inspect", variable: e.target.value });
    },
  });
  fill(
    bar,
    el("span", { class: "title" }, context.title || "No CAD tab"),
    name,
    el("button", {
      title: "Inspect this variable",
      onclick: () => bridge.post({ kind: "inspect", variable: name.value }),
    }, "Inspect"),
    el("button", {
      title: "Inspect the variable at the editor's caret (CAD: Inspect Variable at Caret)",
      onclick: () => bridge.post({ kind: "inspect_caret" }),
    }, "At caret"),
    el("button", {
      title: "Remove the inspector's highlight from the 3D preview",
      onclick: () => {
        chosen = null;
        bridge.post({ kind: "clear" });
        render();
      },
    }, "Clear"),
  );
}

function highlight(key, paths) {
  chosen = key;
  bridge.post({ kind: "highlight", paths: paths.filter(Boolean) });
  render();
}

function render() {
  toolbar();
  if (!result) {
    fill(main, el("div", { class: "empty" },
      context.ready
        ? "Type a variable name (a Workplane, a ShapeList, a builder) or use At caret."
        : "Run the script first, then inspect its variables."));
    return;
  }
  if (result.pending) {
    fill(main, el("div", { class: "empty" }, `Inspecting ${result.variable}…`));
    return;
  }
  if (result.error) {
    fill(main, el("div", { class: "empty err" }, result.error));
    return;
  }
  const frames = result.frames || [];
  if (!frames.length) {
    fill(main, el("div", { class: "empty" }, `${result.variable}: nothing to inspect.`));
    return;
  }
  const rows = [];
  frames.forEach((f, i) => {
    const objs = Array.isArray(f.objects) ? f.objects : [];
    const key = `f${i}`;
    rows.push(
      el(
        "div",
        {
          class: `row${chosen === key ? " selected" : ""}`,
          title: f.plane ? `plane: ${typeof f.plane === "string" ? f.plane : JSON.stringify(f.plane)}` : "",
          onclick: () => highlight(key, objs.map((o) => o.path)),
        },
        el("span", { class: "name" }, f.label || `step ${i + 1}`),
        el("span", { class: "kind" }, `${objs.length} object${objs.length === 1 ? "" : "s"}`),
      ),
    );
    objs.forEach((o, j) => {
      const okey = `${key}o${j}`;
      rows.push(
        el(
          "div",
          {
            class: `row${chosen === okey ? " selected" : ""}`,
            onclick: () => highlight(okey, [o.path]),
          },
          el("span", { style: { width: "14px", flex: "0 0 auto" } }),
          el("span", { class: "name mono", title: o.value || "" }, o.value || o.type || "?"),
          el("span", { class: "kind" }, o.type || ""),
        ),
      );
    });
  });
  fill(main, el("div", { class: "muted", style: { padding: "3px 6px" } }, result.variable), rows);
}

bridge.onMessage((msg) => {
  if (msg?.kind === "context") {
    context = msg;
    if (!msg.ready) result = null;
    render();
  } else if (msg?.kind === "frames") {
    result = msg;
    chosen = null;
    render();
  }
});
render();
bridge.post({ kind: "hello" });
