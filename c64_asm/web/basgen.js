// C64: Show Generated BASIC — the numbered BASIC V2 of a structured BASIC file. Each row is
// a BASIC line with the source lines it came from; the caret's source line lights up its
// row, a click goes to the source line. Everything comes from the plugin (textContent only).
const $ = (id) => document.getElementById(id);
const rowsEl = $("rows");
const label = $("label");
const count = $("count");
const errors = $("errors");
let bySource = new Map(); // source line -> row element

function setCursor(line) {
  for (const el of document.querySelectorAll(".row.cur")) el.classList.remove("cur");
  const el = bySource.get(line);
  if (el) {
    el.classList.add("cur");
    el.scrollIntoView({ block: "nearest" });
  }
}

function render(msg) {
  label.textContent = typeof msg.name === "string" ? `BASIC V2 of ${msg.name}` : "";
  const rows = Array.isArray(msg.rows) ? msg.rows : [];
  count.textContent = `${rows.length} lines`;
  const errs = Array.isArray(msg.errors) ? msg.errors.filter((e) => typeof e === "string") : [];
  errors.hidden = !errs.length;
  errors.textContent = errs.join("\n");
  bySource = new Map();
  const frag = document.createDocumentFragment();
  for (const row of rows) {
    if (!Array.isArray(row)) continue;
    const [number, text, first, sources] = row;
    if (!Number.isInteger(number) || typeof text !== "string") continue;
    const el = document.createElement("div");
    el.className = "row";
    const num = document.createElement("span");
    num.className = "num";
    num.textContent = String(number);
    const code = document.createElement("span");
    code.className = "code";
    code.textContent = text;
    const src = document.createElement("span");
    src.className = "src";
    const lines = Array.isArray(sources) ? sources.filter(Number.isInteger) : [];
    src.textContent = lines.length ? `← ${lines.join(", ")}` : "";
    el.append(num, code, src);
    if (Number.isInteger(first)) el.dataset.line = String(first);
    for (const l of lines) if (!bySource.has(l)) bySource.set(l, el);
    frag.append(el);
  }
  rowsEl.replaceChildren(frag);
  if (Number.isInteger(msg.cursor)) setCursor(msg.cursor);
}

u3k.onMessage((msg) => {
  if (!msg || typeof msg !== "object") return;
  if (msg.kind === "result") render(msg);
  else if (msg.kind === "cursor" && Number.isInteger(msg.line)) setCursor(msg.line);
});
rowsEl.addEventListener("click", (e) => {
  const row = e.target.closest(".row[data-line]");
  if (row) u3k.post({ kind: "goto", line: Number(row.dataset.line) });
});
u3k.post({ kind: "ready" });
