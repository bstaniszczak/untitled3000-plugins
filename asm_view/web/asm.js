// The assembly preview: rows of instructions with their source lines. The caret's line
// lights up its rows; hovering a row lights up its line in the editor; a click jumps there.
const $ = (id) => document.getElementById(id);
const opt = $("opt");
const intel = $("intel");
const intelBox = $("intel-box");
const label = $("label");
const time = $("time");
const error = $("error");
const rowsEl = $("rows");

let byLine = new Map(); // source line → row elements
let current = null;

function setCursor(line, scroll) {
  for (const el of document.querySelectorAll(".row.cur")) el.classList.remove("cur");
  current = line;
  const els = byLine.get(line) || [];
  for (const el of els) el.classList.add("cur");
  if (scroll && els.length) els[0].scrollIntoView({ block: "nearest" });
}

function render(msg) {
  document.body.classList.remove("busy");
  label.textContent = msg.label || "";
  time.textContent = msg.seconds !== undefined && !msg.error ? `${msg.seconds} s` : "";
  if (msg.opt) opt.value = msg.opt;
  if (msg.intel !== undefined) intel.checked = msg.intel;
  intelBox.hidden = !msg.intel_applies; // Intel / AT&T: x86 targets only
  error.hidden = !msg.error;
  error.textContent = msg.error || "";
  byLine = new Map();
  const frag = document.createDocumentFragment();
  for (const [text, line, kind] of msg.rows || []) {
    const el = document.createElement("div");
    el.className = "row" + (kind === "label" ? " label" : "") + (line == null && kind !== "label" ? " other" : "");
    const ln = document.createElement("span");
    ln.className = "ln";
    ln.textContent = line == null ? "" : String(line);
    const code = document.createElement("span");
    code.textContent = kind === "label" ? text : "  " + text;
    el.append(ln, code);
    if (line != null) {
      el.dataset.line = String(line);
      el.classList.add(`c${line % 6}`);
      if (!byLine.has(line)) byLine.set(line, []);
      byLine.get(line).push(el);
    }
    frag.append(el);
  }
  rowsEl.replaceChildren(frag);
  if (!msg.error && !(msg.rows || []).length) {
    rowsEl.textContent = "No code: functions that are not used or exported may be optimised away.";
  }
  if (msg.cursor != null) setCursor(msg.cursor, true);
}

u3k.onMessage((msg) => {
  if (!msg) return;
  if (msg.kind === "busy") document.body.classList.add("busy");
  else if (msg.kind === "result") render(msg);
  else if (msg.kind === "cursor") setCursor(msg.line, true);
});

rowsEl.addEventListener("mouseover", (e) => {
  const row = e.target.closest(".row[data-line]");
  u3k.post({ kind: "hover", line: row ? Number(row.dataset.line) : null });
});
rowsEl.addEventListener("mouseleave", () => u3k.post({ kind: "hover", line: null }));
rowsEl.addEventListener("click", (e) => {
  const row = e.target.closest(".row[data-line]");
  if (row) u3k.post({ kind: "goto", line: Number(row.dataset.line) });
});
function options() {
  u3k.post({ kind: "options", opt: opt.value, intel: intel.checked });
}
opt.addEventListener("change", options);
intel.addEventListener("change", options);
u3k.post({ kind: "ready" });
