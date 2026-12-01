// The Django diagram pane: renders the Mermaid text the plugin sends (model ER diagrams,
// migration graphs) with the vendored Mermaid, securityLevel "strict" (no HTML labels, no
// click scripts of the diagram's own); pan by dragging, Ctrl+wheel / buttons to zoom; a
// click on a model / migration asks the plugin to open it. Reports each render back
// (kind "rendered") so problems reach the Plugins log.
const $ = (id) => document.getElementById(id);
const viewport = $("viewport");
const canvas = $("canvas");
const title = $("title");
const statusLine = $("status");
const empty = $("empty");

let current = null; // {title, text, nodes, status, static}
let seq = 0;
let scale = 1;
let tx = 0;
let ty = 0;

function mermaidTheme() {
  return u3k.theme && u3k.theme.dark ? "dark" : "default";
}

function apply() {
  canvas.style.transform = `translate(${tx}px, ${ty}px) scale(${scale})`;
}

function svgSize() {
  const svg = canvas.querySelector("svg");
  if (!svg) return null;
  const box = svg.viewBox && svg.viewBox.baseVal;
  if (box && box.width && box.height) return { w: box.width, h: box.height };
  const r = svg.getBoundingClientRect();
  return { w: r.width / scale, h: r.height / scale };
}

function fit() {
  const size = svgSize();
  if (!size) return;
  const pad = 16;
  const w = viewport.clientWidth - 2 * pad;
  const h = viewport.clientHeight - 2 * pad;
  scale = Math.min(1.5, Math.max(0.05, Math.min(w / size.w, h / size.h)));
  tx = pad + Math.max(0, (w - size.w * scale) / 2);
  ty = pad;
  apply();
}

function zoom(factor, cx, cy) {
  const next = Math.min(8, Math.max(0.05, scale * factor));
  const x = cx === undefined ? viewport.clientWidth / 2 : cx;
  const y = cy === undefined ? viewport.clientHeight / 2 : cy;
  tx = x - ((x - tx) * next) / scale;
  ty = y - ((y - ty) * next) / scale;
  scale = next;
  apply();
}

// a diagram node's element: Mermaid ids look like "<svg id>-flowchart-<node>-<n>" or
// "<svg id>-entity-<node>-<n>"; newer versions also set data-id
function hookNodes(nodes) {
  const wanted = [...nodes].sort((a, b) => b.length - a.length);
  const taken = new Set();
  for (const el of canvas.querySelectorAll("g[id], g[data-id]")) {
    const id = el.getAttribute("data-id") || "";
    const domId = el.id || "";
    const node = wanted.find(
      (n) =>
        id === n ||
        domId === n ||
        domId.endsWith(`-${n}`) ||
        domId.includes(`-${n}-`),
    );
    if (!node || taken.has(el)) continue;
    taken.add(el);
    el.classList.add("u3k-open");
    el.addEventListener("click", (e) => {
      if (moved) return;
      e.stopPropagation();
      u3k.post({ kind: "open", id: node });
    });
  }
  return taken.size;
}

async function draw() {
  if (!current) return;
  const id = `u3kd${++seq}`;
  const started = performance.now();
  title.textContent = current.title || "Diagram";
  statusLine.hidden = !current.status;
  statusLine.textContent = current.status || "";
  statusLine.className = `status ${current.static ? "static" : "muted"}`;
  empty.hidden = true;
  try {
    if (!window.mermaid) throw new Error("Mermaid did not load (vendor/mermaid/mermaid.min.js)");
    window.mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      theme: mermaidTheme(),
      maxTextSize: 5000000,
      maxEdges: 20000,
      er: { useMaxWidth: false },
      flowchart: { useMaxWidth: false },
    });
    const { svg } = await window.mermaid.render(id, current.text);
    canvas.innerHTML = svg; // Mermaid's own output, sanitised (securityLevel "strict")
    const hooked = hookNodes(current.nodes || []);
    fit();
    u3k.post({
      kind: "rendered",
      ok: true,
      ms: Math.round(performance.now() - started),
      bytes: svg.length,
      hooked,
      title: current.title,
    });
  } catch (e) {
    for (const el of document.querySelectorAll(`#${id}, #d${id}`)) el.remove();
    canvas.replaceChildren();
    const box = document.createElement("div");
    box.id = "error";
    box.textContent = `The diagram could not be drawn:\n${(e && e.message) || e}`;
    canvas.append(box);
    scale = 1;
    tx = 0;
    ty = 0;
    apply();
    u3k.post({ kind: "rendered", ok: false, error: String((e && e.message) || e) });
  }
}

let dragging = null;
let moved = false;

viewport.addEventListener("pointerdown", (e) => {
  if (e.button !== 0) return;
  dragging = { x: e.clientX, y: e.clientY, tx, ty };
  moved = false;
});

window.addEventListener("pointermove", (e) => {
  if (!dragging) return;
  const dx = e.clientX - dragging.x;
  const dy = e.clientY - dragging.y;
  if (!moved && Math.abs(dx) + Math.abs(dy) < 4) return;
  moved = true;
  viewport.classList.add("dragging");
  tx = dragging.tx + dx;
  ty = dragging.ty + dy;
  apply();
});

window.addEventListener("pointerup", () => {
  dragging = null;
  viewport.classList.remove("dragging");
  setTimeout(() => {
    moved = false;
  }, 0);
});

viewport.addEventListener(
  "wheel",
  (e) => {
    if (e.ctrlKey) {
      const r = viewport.getBoundingClientRect();
      zoom(e.deltaY < 0 ? 1.15 : 1 / 1.15, e.clientX - r.left, e.clientY - r.top);
    } else {
      tx -= e.shiftKey ? e.deltaY : e.deltaX;
      ty -= e.shiftKey ? 0 : e.deltaY;
      apply();
    }
    e.preventDefault();
  },
  { passive: false },
);

$("zoom-in").addEventListener("click", () => zoom(1.25));
$("zoom-out").addEventListener("click", () => zoom(1 / 1.25));
$("fit").addEventListener("click", fit);
$("actual").addEventListener("click", () => {
  scale = 1;
  tx = 16;
  ty = 16;
  apply();
});

u3k.onTheme(() => draw());

u3k.onMessage((msg) => {
  if (!msg || typeof msg !== "object") return;
  if (msg.kind === "diagram") {
    current = msg;
    draw();
  }
});

u3k.post({ kind: "ready" });
