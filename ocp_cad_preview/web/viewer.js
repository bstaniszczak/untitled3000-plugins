// The 3D preview of a CadQuery / build123d tab. Messages from the plugin (main.py):
//   config {config}            the viewer settings (mode, ortho, control, grid, axes, …)
//   model {run, model, styles, override, removed, edge_colors, fit}   a run's objects
//   styles {styles, override, removed}                   the user's display choices
//   status {state, summary, has_model}     running / ok / paused (debugger) / error / cancelled
//   not_cad {on, message}      a Python tab that is no CAD script
//   action {action}            fit, iso, top …, toggle_ortho, toggle_grid, tool_select …
//   highlight {paths}          mark objects / components (backend paths), [] clears
//   overlay {model}            the inspector's extra shapes (null removes them)
//   pick_info {picks, info | error | pending}   the backend's answer to a pick
//   measure_result {tool, seq, picks, center, result | error}
//   screenshot {id, name}      send the PNG with u3k.postBlob(name, …), or screenshot {id, error}
// To the plugin: hello {webgl2, version, error}, rendered {run, ok, error}, pick, selection,
// measure, insert {code}, copied {code}, run, cancel.

import { bridge, copyText, el, fill } from "./dom.js";
import {
  cameraOptions,
  classifyPick,
  displayPlan,
  exactResponse,
  measurePicks,
  pickRows,
  rootOf,
  selectionPicks,
  styledModel,
  toViewer,
} from "./viewer_logic.js";

const $ = (id) => document.getElementById(id);
const stage = $("stage");
const cad = $("cad");

let viewer = null;
let config = {};
let current = null; // {run, model, styles, override, removed}
let colorsKey = "";
let measureSeq = 0;
let savedCamera = cameraOptions(bridge.state?.camera);
let cameraTimer = 0;

/** The bytes of a ``data:image/png;base64,…`` URL. */
function pngBytes(url) {
  const comma = url.indexOf(",");
  const text = atob(url.slice(comma + 1));
  const bytes = new Uint8Array(text.length);
  for (let i = 0; i < text.length; i += 1) bytes[i] = text.charCodeAt(i);
  return bytes;
}

// -- status line and notices ------------------------------------------------------------------
function setStatus(state, text) {
  $("state").className = `dot ${state || ""}`;
  $("status").textContent = text || "";
  $("status").title = text || "";
  $("run").hidden = state === "running";
  $("cancel").hidden = state !== "running";
}

function notice(title, text, { error = false, overlay = false } = {}) {
  const box = $("notice");
  if (!title) {
    box.hidden = true;
    return;
  }
  box.className = [error ? "error" : "", overlay ? "overlay" : ""].join(" ");
  $("notice-title").textContent = title;
  $("notice-text").textContent = text || "";
  box.hidden = false;
}

// -- the viewer -------------------------------------------------------------------------------
function size() {
  return { width: Math.max(cad.clientWidth, 200), height: Math.max(cad.clientHeight - 4, 150) };
}

function theme() {
  return bridge.theme?.dark ? "dark" : "light";
}

function rememberCamera() {
  clearTimeout(cameraTimer);
  cameraTimer = setTimeout(() => {
    const cam = viewer?.camera();
    if (cam) {
      savedCamera = cam;
      bridge.setState({ ...(bridge.state || {}), camera: cam });
    }
  }, 400);
}

async function start() {
  const { createViewer, webgl2Available, VIEWER_VERSION } = await import("./tcv_adapter.js");
  if (!webgl2Available()) {
    notice(
      "No 3D in this web view",
      "The 3D preview needs WebGL 2, which this system's web view does not offer " +
        "(on Linux: WebKitGTK with hardware acceleration). Objects, Variables, Console and " +
        "Log still work.",
      { error: true },
    );
    bridge.post({ kind: "hello", webgl2: false, version: VIEWER_VERSION });
    return;
  }
  const { width, height } = size();
  viewer = createViewer(
    cad,
    { width, height, theme: theme(), ortho: true, control: "orbit" },
    {
      onPick: (pick) => {
        const p = classifyPick(rootOf(current?.model), pick);
        if (p && current) bridge.post({ kind: "pick", run: current.run, ...p });
      },
      onSelection: (selected) => {
        if (current) {
          const picks = selectionPicks(rootOf(current.model), selected);
          bridge.post({ kind: "selection", run: current.run, picks });
        }
      },
      onMeasure: (ids) => {
        if (!current) return;
        const { picks, center } = measurePicks(rootOf(current.model), ids);
        const tool = viewer?.activeTool();
        const need = tool === "distance" ? 2 : 1;
        if (picks.length === need && (tool === "distance" || tool === "properties")) {
          measureSeq += 1;
          bridge.post({ kind: "measure", run: current.run, tool, picks, center, seq: measureSeq });
        }
      },
      onCamera: rememberCamera,
      onError: (message) => bridge.post({ kind: "page_error", message }),
    },
  );
  new ResizeObserver(() => {
    const s = size();
    viewer.resize(s.width, s.height);
  }).observe(cad);
  bridge.onTheme?.(() => viewer.setTheme(theme()));
  bridge.post({ kind: "hello", webgl2: true, version: VIEWER_VERSION });
}

function applyConfig(next) {
  config = next || {};
  viewer?.configure({
    ortho: config.ortho,
    control: config.control,
    grid: config.grid,
    axes: config.axes,
    edgeColor: config.edge_color,
    transparency: config.transparency,
  });
  if (current) showStyles();
}

function plan() {
  return displayPlan(
    current.model,
    current.styles,
    current.override,
    current.removed,
    config.transparency ?? 0.5,
    config.mode || "shaded",
  );
}

function render(fit) {
  if (!viewer || !current?.model) return;
  const p = plan();
  colorsKey = JSON.stringify(p.colors);
  const cam = fit ? null : (viewer.rendered ? viewer.camera() : savedCamera);
  try {
    viewer.render(styledModel(current.model, p.colors), cam);
    viewer.setStates(p.states);
    viewer.setTransparent(p.transparent);
    viewer.setEdgeColors(current.edgeColors);
    bridge.post({ kind: "rendered", run: current.run, ok: true });
  } catch (e) {
    bridge.post({ kind: "rendered", run: current.run, ok: false, error: String(e) });
  }
}

function showStyles() {
  if (!viewer?.rendered || !current?.model) return;
  const p = plan();
  if (JSON.stringify(p.colors) !== colorsKey) {
    render(false);
    return;
  }
  viewer.setStates(p.states);
  viewer.setTransparent(p.transparent);
}

// -- the pick info panel ----------------------------------------------------------------------
function hintRow(code, label, insert = true) {
  return el(
    "div",
    { class: "hint" },
    el("code", { title: label || code }, code),
    el("button", {
      type: "button",
      title: "Copy to the clipboard",
      onclick: async () => {
        await copyText(code);
        bridge.post({ kind: "copied", code });
      },
    }, "Copy"),
    insert && el("button", {
      type: "button",
      title: "Insert at the editor's caret",
      onclick: () => bridge.post({ kind: "insert", code }),
    }, "Insert at caret"),
  );
}

function showPickInfo(msg) {
  const body = $("info-body");
  const n = (msg.picks || []).length;
  $("info-title").textContent = n > 1 ? `${n} picked` : "Picked";
  if (!n || (msg.info === null && !msg.pending && !msg.error)) {
    $("info").hidden = true;
    return;
  }
  $("info").hidden = false;
  if (msg.pending) {
    fill(body, el("div", { class: "muted" }, "Identifying…"));
    return;
  }
  if (msg.error) {
    fill(body, el("div", { class: "err" }, msg.error));
    return;
  }
  const { blocks, hints, indexForm } = pickRows(msg.info);
  const out = blocks.map((b) =>
    el(
      "div",
      { class: "pick-block" },
      el("div", { class: "pick-path" }, b.path),
      el("table", { class: "kv" },
        b.rows.map(([k, v]) => el("tr", {}, el("td", {}, k), el("td", {}, v)))),
    ),
  );
  out.push(el("div", { class: "hints-title" }, hints.length ? "Selectors" : "No stable selector"));
  for (const h of hints) {
    const label = `${h.library}${h.count ? ` · selects ${h.count}` : ""}`;
    out.push(hintRow(h.code, label));
  }
  if (indexForm) {
    out.push(el("div", { class: "hints-title" }, "Index ", el("span", { class: "fragile" },
      "— fragile: changes when the model changes")));
    // several elements: a display string of suffixes ("…, …"), copied but never inserted
    out.push(hintRow(indexForm, "index — fragile", !indexForm.includes(", ")));
  }
  fill(body, out);
}

$("info-close").addEventListener("click", () => {
  $("info").hidden = true;
});
$("run").addEventListener("click", () => bridge.post({ kind: "run" }));
$("cancel").addEventListener("click", () => bridge.post({ kind: "cancel" }));

// -- messages ---------------------------------------------------------------------------------
async function onMessage(msg) {
  if (!msg || typeof msg !== "object") return;
  switch (msg.kind) {
    case "config":
      applyConfig(msg.config);
      break;
    case "model": {
      const first = !current;
      current = {
        run: msg.run,
        model: msg.model,
        styles: msg.styles || {},
        override: msg.override ?? null,
        removed: msg.removed || [],
        edgeColors: msg.edge_colors || {},
      };
      $("info").hidden = true;
      if (!msg.model) {
        viewer?.clear();
        notice("Nothing to show", "The script shows no objects: call show_object(…).",
          { overlay: true });
        break;
      }
      notice(null);
      render(!!msg.fit || (first && !savedCamera));
      break;
    }
    case "styles":
      if (current) {
        current.styles = msg.styles || {};
        current.override = msg.override ?? null;
        current.removed = msg.removed || [];
        showStyles();
      }
      break;
    case "status": {
      const state = msg.state;
      setStatus(state, msg.summary);
      stage.classList.toggle("stale", state === "error" && !!msg.has_model);
      if (state === "error" || state === "cancelled") {
        notice(state === "error" ? "The script failed" : "Stopped", msg.summary,
          { error: state === "error", overlay: !!msg.has_model });
      } else if (state === "ok" || state === "running" || state === "paused") {
        if (!$("notice").classList.contains("not-cad")) notice(null);
      }
      break;
    }
    case "not_cad":
      if (msg.on) {
        notice("Not a CAD script", msg.message || "");
        $("notice").classList.add("not-cad");
        setStatus("", "Not run: no cadquery / build123d import");
      } else {
        $("notice").classList.remove("not-cad");
        notice(null);
        setStatus("", "Save (or CAD: Run) to run the script");
      }
      break;
    case "action":
      if (!viewer?.action(msg.action)) setStatus("", `Nothing to ${msg.action} yet`);
      break;
    case "highlight":
      if (current) {
        const root = rootOf(current.model);
        viewer?.highlight((msg.paths || []).map((p) => toViewer(root, p)));
      }
      break;
    case "overlay":
      if (current) viewer?.setOverlay(rootOf(current.model), msg.model || null);
      break;
    case "pick_info":
      showPickInfo(msg);
      break;
    case "measure_result":
      if (msg.seq === measureSeq && !msg.error && current) {
        const root = rootOf(current.model);
        const ids = (msg.picks || []).map((p) => toViewer(root, p.component));
        viewer?.applyExactMeasurement(msg.tool, ids,
          (mesh) => exactResponse(mesh, msg.result, !!msg.center));
      }
      break;
    case "screenshot": {
      // the PNG goes as a blob (u3k.postBlob: no 4 MB message limit), an error as a message
      try {
        const url = viewer ? await viewer.screenshot() : null;
        if (!url) throw new Error("no image (no 3D view)");
        await bridge.postBlob(msg.name, pngBytes(url));
      } catch (e) {
        bridge.post({ kind: "screenshot", id: msg.id, error: String(e?.message || e) });
      }
      break;
    }
    case "probe": // the editor tests: what the page shows
      bridge.post({
        kind: "probe",
        viewer: viewer ? viewer.probe() : null,
        notice: $("notice").hidden ? null : $("notice-text").textContent,
        stale: stage.classList.contains("stale"),
        status: $("status").textContent,
        info: $("info").hidden ? null : $("info-body").textContent,
      });
      break;
    case "probe_pick": // the editor tests: a pick as the viewer's tree / a double click makes it
      if (viewer?.rendered && current) {
        const root = rootOf(current.model);
        viewer.pickNode(toViewer(root, msg.path), msg.component ? toViewer(root, msg.component) : null);
      }
      break;
    default:
      break;
  }
}

setStatus("", "Waiting for the first run…");
start()
  .catch((e) => {
    notice("The 3D viewer could not start", String(e?.stack || e), { error: true });
    bridge.post({ kind: "hello", webgl2: null, error: String(e) });
  })
  .finally(() => bridge.onMessage((msg) => {
    onMessage(msg).catch((e) => bridge.post({ kind: "page_error", message: String(e) }));
  }));
