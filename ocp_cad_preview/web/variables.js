// The Variables pane: the script's variables after the last run (name, type, value) — or,
// while the debugger is stopped (CAD: Debug Script), the stopped frame's locals. CAD
// objects can be shown (show_object in the console; when debugging: selected in 3D, where
// they are shown already) or inspected (Inspector pane).
// From the plugin: variables {title, variables: [{name, type, value, cad}], debug}.
// To the plugin: hello, show {name}, inspect {name}.

import { bridge, el, fill } from "./dom.js";

const bar = document.getElementById("bar");
const main = document.getElementById("main");
let data = { variables: [], title: "" };
let filter = "";
let cadOnly = false;

function render() {
  const search = el("input", {
    type: "text",
    placeholder: "Filter",
    value: filter,
    oninput: (e) => {
      filter = e.target.value;
      table();
    },
  });
  const only = el("input", {
    type: "checkbox",
    id: "cad-only",
    checked: cadOnly,
    onchange: (e) => {
      cadOnly = e.target.checked;
      table();
    },
  });
  fill(
    bar,
    el("span", { class: "title", title: data.title }, data.title || "No CAD tab"),
    search,
    only,
    el("label", { for: "cad-only" }, "CAD only"),
  );
  table();
}

function table() {
  const f = filter.trim().toLowerCase();
  const rows = (data.variables || []).filter(
    (v) => (!cadOnly || v.cad) && (!f || v.name.toLowerCase().includes(f)),
  );
  if (!rows.length) {
    fill(main, el("div", { class: "empty" },
      (data.variables || []).length ? "No variable matches." : "No variables: run the script."));
    return;
  }
  fill(
    main,
    el(
      "table",
      { class: "grid" },
      el("tr", {}, el("th", {}, "Name"), el("th", {}, "Type"), el("th", {}, "Value"), el("th", {})),
      rows.map((v) =>
        el(
          "tr",
          {},
          el("td", { class: "mono" }, v.name),
          el("td", { class: "muted" }, v.type),
          el("td", { class: "mono", title: v.value }, v.value),
          el(
            "td",
            { style: { whiteSpace: "nowrap" } },
            v.cad &&
              el("button", {
                class: "small",
                title: data.debug
                  ? "Select it in the 3D preview (the stopped frame's CAD locals are shown)"
                  : "show_object() it in the 3D preview",
                onclick: () => bridge.post({ kind: "show", name: v.name }),
              }, data.debug ? "select" : "show"),
            v.cad &&
              el("button", {
                class: "small",
                title: "Inspect it (Inspector pane)",
                onclick: () => bridge.post({ kind: "inspect", name: v.name }),
              }, "inspect"),
          ),
        ),
      ),
    ),
  );
}

bridge.onMessage((msg) => {
  if (msg?.kind === "variables") {
    data = msg;
    render();
  }
});
render();
bridge.post({ kind: "hello" });
