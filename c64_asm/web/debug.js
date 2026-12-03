// The C64 debug pane: buttons, the registers and flags, the disassembly at PC, a memory
// editor, the C64's screen with the VIC's state, breakpoints and watchpoints. Everything
// comes from the plugin (u3k.onMessage) and is shown with textContent / canvas pixels only;
// the controls post commands back (the plugin checks every field again).
const $ = (id) => document.getElementById(id);
const statusEl = $("status");
const cyclesEl = $("cycles");
const hitEl = $("hit");
const regsEl = $("regs");
const flagsEl = $("flags");
const codeEl = $("code");
const memEl = $("memory");
const varsEl = $("vars");
const addr = $("addr");
const preset = $("preset");
const charset = $("charset");
const canvas = $("canvas");
const boxes = $("boxes");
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
let memory = null; // {start, bytes: Uint8Array, changed: Set}
let screen = null; // the last valid picture
let pendingFocus = null; // a breakpoint id whose condition field gets the focus

const hex = (n, w) => "$" + n.toString(16).toUpperCase().padStart(w, "0");
const num = (v, lo, hi, d = 0) => (Number.isInteger(v) && v >= lo && v <= hi ? v : d);
const str = (v, max = 300) => (typeof v === "string" ? v.slice(0, max) : "");

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

function enable() {
  buttons.stop.disabled = !debugging;
  buttons.pause.disabled = !debugging || stopped;
  for (const b of [buttons.resume, buttons.over, buttons.into, buttons.out, buttons.instr]) {
    b.disabled = !debugging || !stopped;
  }
  memEl.classList.toggle("editable", stopped);
}

// -- the memory editor --------------------------------------------------------------------
const PETSCII_EXTRA = { 0x5b: "[", 0x5c: "£", 0x5d: "]", 0x5e: "↑", 0x5f: "←" };
function petscii(b) {
  if (b >= 0x20 && b <= 0x5a) return String.fromCharCode(b);
  if (b >= 0xc1 && b <= 0xda) return String.fromCharCode(b - 0x80);
  return PETSCII_EXTRA[b] || ".";
}
function screenCode(b) {
  b &= 0x7f;
  if (b === 0) return "@";
  if (b <= 0x1a) return String.fromCharCode(0x40 + b);
  if (b <= 0x1f) return "[£]↑←"[b - 0x1b];
  if (b <= 0x3f) return String.fromCharCode(b);
  return ".";
}

function parseHexBytes(text) {
  if (typeof text !== "string" || text.length > 2048 || !/^(?:[0-9a-f]{2})*$/i.test(text)) {
    return new Uint8Array(0);
  }
  const out = new Uint8Array(text.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(text.substr(i * 2, 2), 16);
  return out;
}

function renderMemory() {
  memEl.replaceChildren();
  if (!memory) return;
  const { start, bytes, changed } = memory;
  const toChar = charset.value === "screen" ? screenCode : petscii;
  for (let i = 0; i < bytes.length; i += 16) {
    const row = el("div", undefined, "mrow");
    row.append(el("span", hex(start + i, 4), "maddr"));
    let text = "";
    for (let j = i; j < Math.min(i + 16, bytes.length); j++) {
      const b = el("span", bytes[j].toString(16).toUpperCase().padStart(2, "0"), "b");
      if (changed.has(j)) b.classList.add("changed");
      b.dataset.offset = String(j);
      row.append(b);
      text += toChar(bytes[j]);
    }
    row.append(el("span", text, "mtext"));
    memEl.append(row);
  }
}

memEl.addEventListener("click", (ev) => {
  const span = ev.target;
  if (!stopped || !memory || !(span instanceof HTMLElement) || !span.classList.contains("b")) {
    return;
  }
  const offset = num(Number(span.dataset.offset), 0, memory.bytes.length - 1, -1);
  if (offset < 0) return;
  const input = el("input", undefined, "mono bedit");
  input.value = span.textContent;
  input.maxLength = 2;
  input.size = 2;
  span.replaceWith(input);
  input.focus();
  input.select();
  let done = false;
  const finish = (save) => {
    if (done) return;
    done = true;
    const v = input.value.trim();
    if (save && /^[0-9a-f]{1,2}$/i.test(v)) {
      u3k.post({ kind: "poke", address: memory.start + offset, value: parseInt(v, 16) });
    }
    input.replaceWith(span);
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") finish(true);
    else if (e.key === "Escape") finish(false);
  });
  input.addEventListener("blur", () => finish(false));
});

// -- registers, code, variables -----------------------------------------------------------
function renderVariables(vars) {
  varsEl.replaceChildren();
  if (!Array.isArray(vars) || !vars.length) return;
  const head = el("tr");
  for (const t of ["Variable", "Address", "Value"]) head.append(el("th", t));
  varsEl.append(head);
  for (const v of vars.slice(0, 64)) {
    const tr = el("tr");
    tr.append(el("td", str(v.name, 100), "k"));
    tr.append(el("td", `${hex(num(v.address, 0, 0xffff), 4)} (${num(v.size, 0, 65535)})`));
    const value = el("td", str(v.value));
    value.title = str(v.bytes);
    tr.append(value);
    varsEl.append(tr);
  }
}

function renderState(msg) {
  const r = msg.registers || {};
  const show = [["PC", 4], ["A", 2], ["X", 2], ["Y", 2], ["SP", 2], ["00", 2], ["01", 2]];
  regsEl.replaceChildren();
  for (const [name, w] of [...show, ["LIN", 0], ["CYC", 0]]) {
    if (!(name in r)) continue;
    const value = num(r[name], 0, 0xffff);
    const tr = el("tr");
    tr.append(el("td", name === "00" || name === "01" ? `$${name}` : name, "k"));
    const v = el("td", w ? hex(value, w) : String(value));
    if (last[name] !== undefined && last[name] !== value && w) v.className = "changed";
    tr.append(v);
    regsEl.append(tr);
  }
  flagsEl.replaceChildren();
  const fl = num(r.FL, 0, 255);
  "NV-BDIZC".split("").forEach((f, i) => {
    flagsEl.append(el("span", f, fl & (0x80 >> i) ? "set" : ""));
  });
  last = r;
  codeEl.replaceChildren();
  (Array.isArray(msg.code) ? msg.code : []).slice(0, 64).forEach((row, i) => {
    const line = el("div", undefined, "row" + (i === 0 ? " pc" : ""));
    line.textContent = `${hex(num(row.address, 0, 0xffff), 4)}  ${str(row.bytes, 12).padEnd(9)} ${str(row.text, 40)}`;
    if (row.line) line.append(el("span", `  ; line ${num(row.line, 0, 1e7)}`, "ln"));
    codeEl.append(line);
  });
  const m = msg.memory || {};
  const bytes = parseHexBytes(m.bytes);
  const changed = new Set(
    (Array.isArray(m.changed) ? m.changed : []).filter((i) => num(i, 0, bytes.length - 1, -1) >= 0),
  );
  memory = { start: num(m.start, 0, 0xffff), bytes, changed };
  addr.value = hex(memory.start, 4);
  renderMemory();
  renderVariables(msg.variables || []);
  const where = msg.where ? ` at ${str(msg.where.file, 200)}:${num(msg.where.line, 0, 1e7)}` : "";
  const note = typeof msg.note === "string" && msg.note ? ` — ${str(msg.note, 200)}` : "";
  statusEl.textContent = (msg.jam ? "CPU JAM" : "Stopped") + where + note;
  statusEl.className = msg.jam ? "jam" : "muted";
  const cycles = num(msg.cycles, 0, Number.MAX_SAFE_INTEGER, -1);
  cyclesEl.textContent = cycles >= 0 ? `+${cycles} cycles` : "";
  const hit = [str(msg.measured), str(msg.hit, 2000)].filter(Boolean).join(" · ");
  hitEl.textContent = hit;
  hitEl.hidden = !hit;
}

// -- the screen -----------------------------------------------------------------------------
function decodePixels(b64, size) {
  if (typeof b64 !== "string" || b64.length > size * 2) return null;
  let raw;
  try {
    raw = atob(b64);
  } catch {
    return null;
  }
  if (raw.length !== size) return null;
  const out = new Uint8Array(size);
  for (let i = 0; i < size; i++) {
    const v = raw.charCodeAt(i);
    if (v > 15) return null;
    out[i] = v;
  }
  return out;
}

function renderScreen(msg) {
  const w = msg.width;
  const h = msg.height;
  if (w !== 384 || h !== 272) return;
  const palette = Array.isArray(msg.palette) ? msg.palette : [];
  if (palette.length !== 16 || !palette.every((c) => /^#[0-9a-f]{6}$/i.test(c))) return;
  const pixels = decodePixels(msg.pixels, w * h);
  if (!pixels) return;
  screen = { w, h, palette, pixels, sprites: Array.isArray(msg.sprites) ? msg.sprites : [] };
  drawScreen();
  const vic = $("vic");
  vic.replaceChildren();
  for (const row of (Array.isArray(msg.info) ? msg.info : []).slice(0, 40)) {
    if (!Array.isArray(row) || row.length !== 2) continue;
    const tr = el("tr");
    tr.append(el("td", str(row[0], 40), "k"), el("td", str(row[1], 200)));
    vic.append(tr);
  }
  const sp = $("sprites");
  sp.replaceChildren();
  const head = el("tr");
  for (const t of ["#", "on", "X", "Y", "colour", "MC", "2x", "data"]) head.append(el("th", t));
  sp.append(head);
  for (const s of screen.sprites.slice(0, 8)) {
    const tr = el("tr", undefined, s.enabled ? "" : "off");
    const expand = (s.expand_x ? "X" : "") + (s.expand_y ? "Y" : "");
    tr.append(
      el("td", String(num(s.n, 0, 7))),
      el("td", s.enabled ? "●" : "·"),
      el("td", String(num(s.x, 0, 511))),
      el("td", String(num(s.y, 0, 255))),
      el("td", String(num(s.color, 0, 15))),
      el("td", s.multicolor ? "yes" : ""),
      el("td", expand),
      el("td", hex(num(s.address, 0, 0xffff), 4)),
    );
    sp.append(tr);
  }
}

function drawScreen() {
  if (!screen) return;
  const { w, h, palette, pixels } = screen;
  const ctx = canvas.getContext("2d");
  const rgb = palette.map((c) => [1, 3, 5].map((i) => parseInt(c.substr(i, 2), 16)));
  const img = ctx.createImageData(w, h);
  for (let i = 0; i < pixels.length; i++) {
    const [r, g, b] = rgb[pixels[i]];
    img.data[i * 4] = r;
    img.data[i * 4 + 1] = g;
    img.data[i * 4 + 2] = b;
    img.data[i * 4 + 3] = 255;
  }
  ctx.putImageData(img, 0, 0);
  if (!boxes.checked) return;
  ctx.font = "10px monospace";
  for (const s of screen.sprites) {
    if (!s.enabled) continue;
    const x = 32 + num(s.x, 0, 511) - 24;
    const y = 36 + num(s.y, 0, 255) - 50;
    const sw = s.expand_x ? 48 : 24;
    const sh = s.expand_y ? 42 : 21;
    ctx.strokeStyle = "#ff00ff";
    ctx.strokeRect(x + 0.5, y + 0.5, sw - 1, sh - 1);
    ctx.fillStyle = "#ff00ff";
    ctx.fillText(String(num(s.n, 0, 7)), x + 1, y - 2);
  }
}
boxes.addEventListener("change", drawScreen);
// crisp pixels when the canvas is shown at least twice its size, smooth below that (an
// uneven scale would draw some rows twice, some once)
new ResizeObserver(() => {
  canvas.classList.toggle("pixelated", canvas.clientWidth * devicePixelRatio >= 2 * canvas.width);
}).observe(canvas);

// -- tabs -------------------------------------------------------------------------------------
function showTab(tab, tell = true) {
  const isScreen = tab === "screen";
  $("tab-memory").classList.toggle("on", !isScreen);
  $("tab-screen").classList.toggle("on", isScreen);
  memEl.hidden = isScreen;
  $("memtools").hidden = isScreen;
  $("screen").hidden = !isScreen;
  $("screentools").hidden = !isScreen;
  if (tell) u3k.post({ kind: "tab", tab: isScreen ? "screen" : "memory" });
}
$("tab-memory").onclick = () => showTab("memory");
$("tab-screen").onclick = () => showTab("screen");

// -- breakpoints and watchpoints --------------------------------------------------------------
function ignoreField(value, onchange) {
  const input = el("input", undefined, "mono ignore");
  input.type = "number";
  input.min = "0";
  input.max = "65535";
  input.value = String(num(value, 0, 65535));
  input.title = "Hits to ignore before it stops";
  input.addEventListener("change", onchange);
  return input;
}

function conditionField(value, onchange) {
  const input = el("input", undefined, "mono cond");
  input.value = str(value, 160);
  input.placeholder = "if…";
  input.maxLength = 160;
  input.title = "A condition VICE checks at each hit: A == $20, X > 5, @io:$d012 == $30";
  input.addEventListener("change", onchange);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") input.blur();
  });
  return input;
}

const ignoreValue = (input) => num(Math.trunc(Number(input.value)), 0, 65535);

function removeButton(onclick) {
  const b = el("button", "✕", "x");
  b.title = "Remove";
  b.onclick = onclick;
  return b;
}

function renderPoints(msg) {
  const ws = $("watches");
  ws.replaceChildren();
  for (const w of (Array.isArray(msg.watches) ? msg.watches : []).slice(0, 64)) {
    const id = num(w.id, 1, 1e9, 0);
    if (!id) continue;
    const tr = el("tr");
    const on = el("input");
    on.type = "checkbox";
    on.checked = !!w.enabled;
    on.title = "Enabled";
    on.onchange = () => u3k.post({ kind: "watch_toggle", id, enabled: on.checked });
    const what = el("td", str(w.expr, 64), "k");
    what.title = str(w.range, 20);
    const cond = conditionField(w.condition, () =>
      u3k.post({ kind: "watch_edit", id, condition: cond.value, ignore: ignoreValue(ign) }),
    );
    const ign = ignoreField(w.ignore, () =>
      u3k.post({ kind: "watch_edit", id, condition: cond.value, ignore: ignoreValue(ign) }),
    );
    const td = (child) => {
      const c = el("td");
      c.append(child);
      return c;
    };
    tr.append(td(on), what, el("td", str(w.range, 20)), el("td", str(w.ops, 3), "ops"));
    tr.append(td(cond), td(ign), el("td", `${num(w.hits, 0, 1e9)}×`, "hits"));
    tr.append(td(removeButton(() => u3k.post({ kind: "watch_remove", id }))));
    if (w.error) tr.append(el("td", str(w.error), "error"));
    ws.append(tr);
  }
  const bs = $("bps");
  bs.replaceChildren();
  for (const b of (Array.isArray(msg.breakpoints) ? msg.breakpoints : []).slice(0, 512)) {
    const id = str(b.id, 200);
    if (!id) continue;
    const tr = el("tr");
    const cond = conditionField(b.condition, () =>
      u3k.post({ kind: "bp_edit", id, condition: cond.value, ignore: ignoreValue(ign) }),
    );
    const ign = ignoreField(b.ignore, () =>
      u3k.post({ kind: "bp_edit", id, condition: cond.value, ignore: ignoreValue(ign) }),
    );
    const td = (child) => {
      const c = el("td");
      c.append(child);
      return c;
    };
    tr.append(el("td", `${str(b.file, 200)}:${num(b.line, 0, 1e7)}`, "k"));
    tr.append(td(cond), td(ign), el("td", `${num(b.hits, 0, 1e9)}×`, "hits"));
    tr.append(td(removeButton(() => u3k.post({ kind: "bp_remove", id }))));
    if (b.error) tr.append(el("td", str(b.error), "error"));
    bs.append(tr);
    if (pendingFocus === id) {
      pendingFocus = null;
      cond.focus();
    }
  }
}

function addWatch() {
  const ops = ["r", "w", "x"].filter((k) => $("w" + k).checked).join("");
  const text = $("wexpr").value.trim();
  if (!text || !ops) return;
  u3k.post({ kind: "watch_add", text: text.slice(0, 64), ops, condition: $("wcond").value, ignore: 0 });
  $("wexpr").value = "";
  $("wcond").value = "";
}
$("wadd").onclick = addWatch;
$("wexpr").addEventListener("keydown", (e) => {
  if (e.key === "Enter") addWatch();
});

// -- messages -------------------------------------------------------------------------------
u3k.onMessage((msg) => {
  if (!msg || typeof msg !== "object") return;
  if (msg.kind === "status") {
    debugging = !!msg.running;
    stopped = false;
    statusEl.textContent = str(msg.text);
    statusEl.className = "muted";
    cyclesEl.textContent = "";
    hitEl.hidden = true;
  } else if (msg.kind === "state") {
    debugging = true;
    stopped = true;
    renderState(msg);
  } else if (msg.kind === "screen") {
    renderScreen(msg);
  } else if (msg.kind === "points") {
    renderPoints(msg);
    $("perror").textContent = "";
  } else if (msg.kind === "point_error") {
    $("perror").textContent = str(msg.text);
  } else if (msg.kind === "edit_breakpoint") {
    pendingFocus = str(msg.id, 200);
  } else if (msg.kind === "watch_focus") {
    $("wexpr").value = str(msg.text, 64);
    $("wexpr").focus();
  } else if (msg.kind === "show_tab") {
    showTab(msg.tab === "screen" ? "screen" : "memory");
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

addr.addEventListener("change", () => {
  const text = addr.value.trim();
  if (text) u3k.post({ kind: "goto", text: text.slice(0, 64) });
});
preset.addEventListener("change", () => {
  if (!preset.value) return;
  addr.value = "$" + preset.value.toUpperCase();
  u3k.post({ kind: "memory", start: parseInt(preset.value, 16) });
  preset.value = "";
});
charset.addEventListener("change", renderMemory);
enable();
u3k.post({ kind: "ready" });
