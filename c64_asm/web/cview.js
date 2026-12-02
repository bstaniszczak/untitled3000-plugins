// The C64: Show 6502 Code pane: cc65's assembly of the C file, each row with its C line and
// cycles. The caret's C line lights up its rows; hovering a row lights up its line in the
// editor; a click moves the caret there. Everything comes from the plugin (u3k.onMessage).
const $ = (id) => document.getElementById(id);
const opt = $("opt");
const here = $("here");
const label = $("label");
const time = $("time");
const error = $("error");
const warnings = $("warnings");
const rowsEl = $("rows");
const compileBtn = $("compile");
const notice = $("notice");

let byLine = new Map(); // C line -> row elements
let sums = {}; // C line -> "12-14 cycles · 9 bytes"

function setCursor(line, scroll) {
  for (const el of document.querySelectorAll(".row.cur")) el.classList.remove("cur");
  const els = byLine.get(line) || [];
  for (const el of els) el.classList.add("cur");
  here.textContent = sums[line] ? `line ${line}: ${sums[line]}` : "";
  if (scroll && els.length) els[0].scrollIntoView({ block: "nearest" });
}

function cell(cls, text) {
  const el = document.createElement("span");
  el.className = cls;
  el.textContent = text;
  return el;
}

function choices(list, value) {
  opt.replaceChildren();
  for (const o of list) {
    const el = document.createElement("option");
    el.value = o;
    el.textContent = o;
    opt.append(el);
  }
  opt.value = value;
}

function setNotice(text) {
  notice.hidden = !text;
  notice.textContent = text || "";
}

function render(msg) {
  document.body.classList.remove("busy", "stale");
  // an editor without trusted folders: cc65 runs only when asked (the Compile button)
  compileBtn.hidden = !msg.manual;
  setNotice(msg.notice);
  label.textContent = msg.label || "";
  time.textContent = msg.seconds !== undefined && !msg.error ? `${msg.seconds} s` : "";
  if (msg.choices) choices(msg.choices, msg.opt);
  else if (msg.opt) opt.value = msg.opt;
  error.hidden = !msg.error;
  error.textContent = msg.error || "";
  warnings.hidden = !msg.warnings;
  warnings.textContent = msg.warnings || "";
  sums = msg.lines || {};
  byLine = new Map();
  const frag = document.createDocumentFragment();
  for (const [kind, text, line, cycles, tip, runtime] of msg.rows || []) {
    const el = document.createElement("div");
    el.className = `row ${kind}`;
    if (kind === "func") {
      el.append(cell("ln", ""), cell("cyc", ""), cell("code", `${text}()`), cell("sum", cycles));
    } else if (kind === "src") {
      el.append(cell("ln", String(line)), cell("cyc", ""), cell("code", text), cell("sum", cycles));
    } else {
      const code = cell("code", kind === "label" || kind === "seg" ? text : "  " + text);
      if (kind === "seg") code.textContent = `.segment "${text}"`;
      if (runtime) {
        // the routine's name, dotted: its tooltip says what it does
        const at = code.textContent.lastIndexOf(runtime);
        code.textContent = code.textContent.slice(0, at);
        code.append(cell("rt", runtime));
      }
      el.append(cell("ln", ""), cell("cyc", cycles || ""), code);
      if (tip) el.title = tip;
    }
    if (line != null) {
      el.dataset.line = String(line);
      el.classList.add(`c${line % 6}`);
      if (!byLine.has(line)) byLine.set(line, []);
      byLine.get(line).push(el);
    }
    frag.append(el);
  }
  if (msg.truncated) {
    frag.append(cell("row muted", "… (the rest is not shown: too long)"));
  }
  rowsEl.replaceChildren(frag);
  if (!msg.error && !msg.notice && !(msg.rows || []).length) {
    rowsEl.textContent = "No code: the file defines no functions or data.";
  }
  if (msg.cursor != null) setCursor(msg.cursor, true);
}

u3k.onMessage((msg) => {
  if (!msg) return;
  if (msg.kind === "busy") document.body.classList.add("busy");
  else if (msg.kind === "result") render(msg);
  else if (msg.kind === "cursor") setCursor(msg.line, true);
  else if (msg.kind === "stale") {
    // the file changed since the code shown was compiled, and nothing compiles by itself
    document.body.classList.add("stale");
    compileBtn.hidden = false;
    setNotice(msg.notice);
  }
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
compileBtn.addEventListener("click", () => u3k.post({ kind: "compile" }));
opt.addEventListener("change", () => u3k.post({ kind: "options", opt: opt.value }));
u3k.post({ kind: "ready" });
