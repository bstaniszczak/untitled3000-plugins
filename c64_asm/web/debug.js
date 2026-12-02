// The C64 debug pane: buttons, the registers and flags, the disassembly at PC and a memory
// window. Everything comes from the plugin (u3k.onMessage); the buttons post commands back.
const $ = (id) => document.getElementById(id);
const statusEl = $("status");
const regsEl = $("regs");
const flagsEl = $("flags");
const codeEl = $("code");
const memEl = $("mem");
const varsEl = $("vars");
const addr = $("addr");
const preset = $("preset");
const buttons = {
  resume: $("resume"),
  pause: $("pause"),
  over: $("over"),
  into: $("into"),
  out: $("out"),
  instr: $("instr"),
  stop: $("stop"),
};
let last = {};
let debugging = false;
let stopped = false;

const hex = (n, w) => "$" + n.toString(16).padStart(w, "0");

function enable() {
  buttons.stop.disabled = !debugging;
  buttons.pause.disabled = !debugging || stopped;
  for (const b of [buttons.resume, buttons.over, buttons.into, buttons.out, buttons.instr]) {
    b.disabled = !debugging || !stopped;
  }
}

function printable(b) {
  return b >= 0x20 && b < 0x7f ? String.fromCharCode(b) : ".";
}

function renderMemory(mem) {
  const bytes = mem.bytes.match(/../g) || [];
  const lines = [];
  for (let i = 0; i < bytes.length; i += 16) {
    const row = bytes.slice(i, i + 16);
    const text = row.map((h) => printable(parseInt(h, 16))).join("");
    lines.push(`${hex(mem.start + i, 4)}  ${row.join(" ").padEnd(47)}  ${text}`);
  }
  memEl.textContent = lines.join("\n");
}

function renderVariables(vars) {
  varsEl.replaceChildren();
  if (!vars.length) return;
  const head = document.createElement("tr");
  for (const t of ["Variable", "Address", "Value"]) {
    const th = document.createElement("th");
    th.textContent = t;
    head.append(th);
  }
  varsEl.append(head);
  for (const v of vars) {
    const tr = document.createElement("tr");
    const name = document.createElement("td");
    name.className = "k";
    name.textContent = v.name;
    const at = document.createElement("td");
    at.textContent = `${hex(v.address, 4)} (${v.size})`;
    const value = document.createElement("td");
    value.textContent = v.value;
    value.title = v.bytes;
    tr.append(name, at, value);
    varsEl.append(tr);
  }
}

function renderState(msg) {
  const r = msg.registers;
  const show = [["PC", 4], ["A", 2], ["X", 2], ["Y", 2], ["SP", 2], ["00", 2], ["01", 2]];
  regsEl.replaceChildren();
  for (const [name, w] of [...show, ["LIN", 0], ["CYC", 0]]) {
    if (!(name in r)) continue;
    const tr = document.createElement("tr");
    const k = document.createElement("td");
    k.className = "k";
    k.textContent = name === "00" || name === "01" ? `$${name}` : name;
    const v = document.createElement("td");
    v.textContent = w ? hex(r[name], w) : String(r[name]);
    if (last[name] !== undefined && last[name] !== r[name] && w) v.className = "changed";
    tr.append(k, v);
    regsEl.append(tr);
  }
  flagsEl.replaceChildren();
  const fl = r.FL ?? 0;
  "NV-BDIZC".split("").forEach((f, i) => {
    const s = document.createElement("span");
    s.textContent = f;
    if (fl & (0x80 >> i)) s.className = "set";
    flagsEl.append(s);
  });
  last = r;
  codeEl.replaceChildren();
  msg.code.forEach((row, i) => {
    const el = document.createElement("div");
    el.className = "row" + (i === 0 ? " pc" : "");
    el.textContent = `${hex(row.address, 4)}  ${row.bytes.padEnd(9)} ${row.text}`;
    if (row.line) {
      const span = document.createElement("span");
      span.className = "ln";
      span.textContent = `  ; line ${row.line}`;
      el.append(span);
    }
    codeEl.append(el);
  });
  renderMemory(msg.memory);
  renderVariables(msg.variables || []);
  const where = msg.where ? ` at ${msg.where.file}:${msg.where.line}` : "";
  const note = typeof msg.note === "string" && msg.note ? ` — ${msg.note}` : "";
  statusEl.textContent = (msg.jam ? "CPU JAM" : "Stopped") + where + note;
  statusEl.className = msg.jam ? "jam" : "muted";
}

u3k.onMessage((msg) => {
  if (!msg) return;
  if (msg.kind === "status") {
    debugging = msg.running;
    stopped = false;
    statusEl.textContent = msg.text;
    statusEl.className = "muted";
  } else if (msg.kind === "state") {
    debugging = true;
    stopped = true;
    renderState(msg);
  }
  enable();
});

buttons.resume.onclick = () => u3k.post({ kind: "resume" });
buttons.pause.onclick = () => u3k.post({ kind: "pause" });
buttons.over.onclick = () => u3k.post({ kind: "step", over: true });
buttons.into.onclick = () => u3k.post({ kind: "step", over: false });
buttons.out.onclick = () => u3k.post({ kind: "step_out" });
buttons.instr.onclick = () => u3k.post({ kind: "instruction" });
buttons.stop.onclick = () => u3k.post({ kind: "stop" });

function parseAddr(text) {
  const t = text.trim().toLowerCase();
  let n;
  if (t.startsWith("$")) n = parseInt(t.slice(1), 16);
  else if (t.startsWith("0x")) n = parseInt(t.slice(2), 16);
  else n = parseInt(t, 10);
  return Number.isFinite(n) ? n : null;
}
addr.addEventListener("change", () => {
  const n = parseAddr(addr.value);
  if (n !== null) u3k.post({ kind: "memory", start: n });
});
preset.addEventListener("change", () => {
  if (!preset.value) return;
  addr.value = "$" + preset.value;
  u3k.post({ kind: "memory", start: parseInt(preset.value, 16) });
  preset.value = "";
});
enable();
u3k.post({ kind: "ready" });
