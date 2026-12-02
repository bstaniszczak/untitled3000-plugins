// The charset editor: 256 characters of 8 x 8 (hires) or 4 x 8 (multicolor) pixels. The
// plugin sends the set read at the caret ({kind: "charset", bytes, count, label}) and the
// ROM sets ({kind: "rom", upper, lower} or {kind: "rom", error}); the page sends
// {kind: "insert", bytes} (Into code), {kind: "load"} and, a moment after each change,
// {kind: "current", bytes} for the screen editor.
import {
  NAMES, PALETTE, blankCharset, charOf, drawChar, flipH, flipV, getPixel, invert, isByteList,
  putChar, rotate, setPixel, shift,
} from "./gfx_logic.js";

const $ = (id) => document.getElementById(id);
const grid = $("grid");
const setCanvas = $("set");
const g = grid.getContext("2d");
const s = setCanvas.getContext("2d");
const MAX_UNDO = 100;

const saved = u3k.state || {};
let set = isByteList(saved.set, 2048) ? saved.set : blankCharset();
let cur = Number.isInteger(saved.cur) && saved.cur >= 0 && saved.cur < 256 ? saved.cur : 1;
let multi = !!saved.multi;
let colors = saved.colors || { bg: 6, fg: 14, mc1: 2, mc2: 7 };
let count = Number.isInteger(saved.count) ? saved.count : 256; // characters in the code
let label = typeof saved.label === "string" ? saved.label : "";
let pen = 3; // multicolor: 1 = 01 ($d022), 2 = 10 ($d023), 3 = 11 (colour RAM)
let clip = null;
let rom = null; // {upper, lower} or {error}
const undo = [];

function remember() {
  u3k.setState({ set, cur, multi, colors, count, label });
}

let currentTimer = 0;
function changed() {
  clearTimeout(currentTimer);
  currentTimer = setTimeout(() => u3k.post({ kind: "current", bytes: set }), 300);
}

function edit(next) {
  undo.push(set);
  if (undo.length > MAX_UNDO) undo.shift();
  set = next;
  changed();
  draw();
}

function mcColors() {
  return [PALETTE[colors.bg], PALETTE[colors.mc1], PALETTE[colors.mc2], PALETTE[colors.fg & 7]];
}

function draw() {
  const rows = charOf(set, cur);
  const cell = grid.width / 8;
  g.fillStyle = PALETTE[colors.bg];
  g.fillRect(0, 0, grid.width, grid.height);
  const pal = mcColors();
  for (let y = 0; y < 8; y++) {
    for (let x = 0; x < (multi ? 4 : 8); x++) {
      const v = getPixel(rows, x, y, multi);
      if (!v) continue;
      g.fillStyle = multi ? pal[v] : PALETTE[colors.fg];
      g.fillRect(x * cell * (multi ? 2 : 1), y * cell, cell * (multi ? 2 : 1), cell);
    }
  }
  g.strokeStyle = "rgba(128,128,128,0.4)";
  g.lineWidth = 1;
  for (let i = 0; i <= 8; i++) {
    if (!multi || i % 2 === 0) {
      g.beginPath();
      g.moveTo(i * cell + 0.5, 0);
      g.lineTo(i * cell + 0.5, grid.height);
      g.stroke();
    }
    g.beginPath();
    g.moveTo(0, i * cell + 0.5);
    g.lineTo(grid.width, i * cell + 0.5);
    g.stroke();
  }
  // the 256 characters, 16 x 16 at 2x
  s.fillStyle = PALETTE[colors.bg];
  s.fillRect(0, 0, 256, 256);
  for (let code = 0; code < 256; code++) {
    const px = (code % 16) * 16;
    const py = Math.floor(code / 16) * 16;
    drawChar(s, set, code, px, py, 2, PALETTE[colors.fg], multi, pal);
    if (code >= count) {
      s.fillStyle = "rgba(128,128,128,0.45)";
      s.fillRect(px, py, 16, 16);
    }
  }
  s.strokeStyle = PALETTE[colors.bg] === "#ffffff" ? "#000" : "#fff";
  s.lineWidth = 2;
  s.strokeRect((cur % 16) * 16 + 1, Math.floor(cur / 16) * 16 + 1, 14, 14);
  const hex = cur.toString(16).padStart(2, "0");
  const bytes = rows.map((b) => "$" + b.toString(16).padStart(2, "0")).join(",");
  $("info").textContent = `character $${hex} (${cur})\n${bytes}\n` +
    `${count} characters in the code` + (multi ? "\nmulticolor: $d016 bit 4, colour RAM 8-15" : "");
  $("source").textContent = label ? `From ${label}` : "Not read from the code yet: Into code writes a new set at the caret";
  $("hires").classList.toggle("on", !multi);
  $("multi").classList.toggle("on", multi);
  $("rotate").disabled = multi;
  for (const id of ["romUpper", "romLower"]) {
    $(id).disabled = !(rom && rom.upper);
    $(id).title = rom && rom.error ? rom.error : $(id).title;
  }
  remember();
}

function swatch(text, key) {
  const wrap = document.createElement("label");
  wrap.className = "swatch";
  wrap.textContent = text;
  const sel = document.createElement("select");
  NAMES.forEach((n, i) => {
    const o = document.createElement("option");
    o.value = String(i);
    o.textContent = `${i} ${n}`;
    sel.append(o);
  });
  sel.value = String(colors[key]);
  sel.onchange = () => {
    colors[key] = Number(sel.value);
    draw();
  };
  wrap.append(sel);
  return wrap;
}

function pens() {
  $("paint").replaceChildren();
  $("paint").append(swatch("Background", "bg"), swatch("Character", "fg"));
  if (multi) {
    $("paint").append(swatch("$d022", "mc1"), swatch("$d023", "mc2"));
    for (const [v, name] of [[1, "01 $d022"], [2, "10 $d023"], [3, "11 colour"]]) {
      const b = document.createElement("button");
      b.className = "pen" + (pen === v ? " on" : "");
      b.textContent = name;
      b.onclick = () => {
        pen = v;
        pens();
      };
      $("paint").append(b);
    }
  }
}

let painting = null;
function put(ev) {
  if (painting === null) return;
  const r = grid.getBoundingClientRect();
  const x = Math.floor(((ev.clientX - r.left) / r.width) * (multi ? 4 : 8));
  const y = Math.floor(((ev.clientY - r.top) / r.height) * 8);
  if (x < 0 || y < 0 || x >= (multi ? 4 : 8) || y >= 8) return;
  const rows = charOf(set, cur);
  if (getPixel(rows, x, y, multi) === painting) return;
  set = putChar(set, cur, setPixel(rows, x, y, painting, multi));
  changed();
  draw();
}
grid.addEventListener("contextmenu", (ev) => ev.preventDefault());
grid.addEventListener("mousedown", (ev) => {
  undo.push(set);
  if (undo.length > MAX_UNDO) undo.shift();
  painting = ev.button === 2 ? 0 : multi ? pen : 1;
  put(ev);
});
grid.addEventListener("mousemove", put);
window.addEventListener("mouseup", () => (painting = null));

setCanvas.addEventListener("mousedown", (ev) => {
  const r = setCanvas.getBoundingClientRect();
  const x = Math.floor(((ev.clientX - r.left) / r.width) * 16);
  const y = Math.floor(((ev.clientY - r.top) / r.height) * 16);
  if (x >= 0 && x < 16 && y >= 0 && y < 16) {
    cur = y * 16 + x;
    draw();
  }
});

const change = (fn) => () => edit(putChar(set, cur, fn(charOf(set, cur))));
$("clear").onclick = change(() => new Array(8).fill(0));
$("invert").onclick = change(invert);
$("fliph").onclick = change((r) => flipH(r, multi));
$("flipv").onclick = change(flipV);
$("rotate").onclick = change(rotate);
$("left").onclick = change((r) => shift(r, -1, 0, multi));
$("right").onclick = change((r) => shift(r, 1, 0, multi));
$("up").onclick = change((r) => shift(r, 0, -1, multi));
$("down").onclick = change((r) => shift(r, 0, 1, multi));
$("copy").onclick = () => (clip = charOf(set, cur));
$("paste").onclick = () => clip && edit(putChar(set, cur, clip));
function undoOne() {
  if (!undo.length) return;
  set = undo.pop();
  changed();
  draw();
}
$("undo").onclick = undoOne;
window.addEventListener("keydown", (ev) => {
  if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "z") {
    ev.preventDefault();
    undoOne();
  }
});
$("romUpper").onclick = () => rom && rom.upper && edit(rom.upper.slice());
$("romLower").onclick = () => rom && rom.lower && edit(rom.lower.slice());
$("blank").onclick = () => edit(blankCharset());
$("hires").onclick = () => { multi = false; pens(); draw(); };
$("multi").onclick = () => { multi = true; pens(); draw(); };
$("load").onclick = () => u3k.post({ kind: "load" });
$("insert").onclick = () => u3k.post({ kind: "insert", bytes: set });

u3k.onMessage((msg) => {
  if (!msg || typeof msg !== "object") return;
  if (msg.kind === "charset" && isByteList(msg.bytes, 2048)) {
    undo.push(set);
    set = msg.bytes.slice();
    count = Number.isInteger(msg.count) && msg.count >= 1 && msg.count <= 256 ? msg.count : 256;
    label = typeof msg.label === "string" ? msg.label.slice(0, 200) : "";
    changed();
    draw();
  } else if (msg.kind === "rom") {
    if (isByteList(msg.upper, 2048) && isByteList(msg.lower, 2048)) {
      rom = { upper: msg.upper, lower: msg.lower };
    } else {
      rom = { error: typeof msg.error === "string" ? msg.error.slice(0, 300) : "no ROM" };
    }
    draw();
  }
});
pens();
draw();
u3k.post({ kind: "ready" });
changed();
