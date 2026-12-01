// The Parameters pane (CQ-editor's): the script's module-level constants assigned literally
// (numbers, booleans, strings). A changed value runs the script with it — the file stays as
// it is — until "Reset"; "Write to code" puts the changed values into the script.
// From the plugin: parameters {title, params: [{name, kind, value, line, override,
// overridden}], changed, debugging}.
// To the plugin: hello, set {name, value}, reset {name?}, write.

import { bridge, el, fill } from "./dom.js";

const bar = document.getElementById("bar");
const main = document.getElementById("main");
let data = { params: [], title: "", changed: 0 };

function input(p) {
  const current = p.overridden ? p.override : p.value;
  if (p.kind === "bool") {
    return el("input", {
      type: "checkbox",
      checked: !!current,
      onchange: (e) => bridge.post({ kind: "set", name: p.name, value: e.target.checked }),
    });
  }
  const numeric = p.kind === "int" || p.kind === "float";
  return el("input", {
    type: numeric ? "number" : "text",
    step: p.kind === "int" ? "1" : "any",
    value: String(current),
    spellcheck: false,
    class: "mono",
    style: { width: "100%", boxSizing: "border-box" },
    onchange: (e) => {
      const raw = e.target.value;
      const value = p.kind === "int" ? Number.parseInt(raw, 10)
        : p.kind === "float" ? Number.parseFloat(raw) : raw;
      if (numeric && !Number.isFinite(value)) {
        e.target.value = String(current);
        return;
      }
      bridge.post({ kind: "set", name: p.name, value });
    },
  });
}

function render() {
  const changed = data.changed || 0;
  fill(
    bar,
    el("span", { class: "title", title: data.title }, data.title || "No CAD tab"),
    changed ? el("span", { class: "muted" }, `${changed} changed`) : null,
    el("button", {
      class: "small",
      disabled: !changed,
      title: "Run with the script's own values again",
      onclick: () => bridge.post({ kind: "reset" }),
    }, "Reset all"),
    el("button", {
      class: "small",
      disabled: !changed,
      title: "Put the changed values into the script (one undo step)",
      onclick: () => bridge.post({ kind: "write" }),
    }, "Write to code"),
  );
  const rows = data.params || [];
  if (!rows.length) {
    fill(main, el("div", { class: "empty" },
      "No parameters: module-level constants like `width = 80.0` appear here after a run."));
    return;
  }
  fill(
    main,
    data.debugging
      ? el("div", { class: "muted", style: { padding: "4px 6px" } },
        "Debugging: the debugger runs the file as saved; changed values apply to runs.")
      : null,
    el(
      "table",
      { class: "grid" },
      el("tr", {}, el("th", {}, "Name"), el("th", {}, "Value"), el("th", {}, "Code"), el("th", {})),
      rows.map((p) =>
        el(
          "tr",
          { title: `line ${p.line} (${p.kind})` },
          el("td", { class: "mono" }, p.overridden ? el("b", {}, p.name) : p.name),
          el("td", { style: { width: "45%" } }, input(p)),
          el("td", { class: "mono muted" }, p.kind === "str" ? JSON.stringify(p.value) : String(p.value)),
          el("td", {},
            p.overridden &&
              el("button", {
                class: "small",
                title: "Back to the script's value",
                onclick: () => bridge.post({ kind: "reset", name: p.name }),
              }, "reset")),
        ),
      ),
    ),
  );
}

bridge.onMessage((msg) => {
  if (msg?.kind === "parameters") {
    data = msg;
    render();
  }
});
render();
bridge.post({ kind: "hello" });
