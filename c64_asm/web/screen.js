// The PETSCII screen editor: 40 x 25 screen codes with a colour each, the border and the
// background, drawn with the ROM's character set or the charset editor's. The plugin sends
// {kind: "screen", chars, colors, border, background, label}, {kind: "rom", upper, lower}
// (or {kind: "rom", error}) and {kind: "charset", bytes} (the charset editor's set); the page
// sends {kind: "insert", chars, colors, border, background} (Into code) and {kind: "load"}.
import {
  CELLS, COLS, NAMES, PALETTE, ROWS, blankCharset, copyBlock, drawChar, floodFill, isByteList,
  linePoints, pasteBlock, rectPoints, screenCode,
} from "./gfx_logic.js";

const $ = (id) => document.getElementById(id);
const canvas = $("screen");
const paletteCanvas = $("palette");
const g = canvas.getContext("2d");
const p = paletteCanvas.getContext("2d");
const EDGE = 32; // border pixels around the 320 x 200 screen
const MAX_UNDO = 100;
canvas.height = 200 + 2 * EDGE;

const saved = u3k.state || {};
let chars = isByteList(saved.chars, CELLS) ? saved.chars : new Array(CELLS).fill(32);
let colors = isByteList(saved.colors, CELLS, 15) ? saved.colors : new Array(CELLS).fill(14);
let border = Number.isInteger(saved.border) ? saved.border & 15 : 14;
let background = Number.isInteger(saved.background) ? saved.background & 15 : 6;
let pen = Number.isInteger(saved.pen) ? saved.pen & 15 : 14;
let code = Number.isInteger(saved.code) ? saved.code & 255 : 81; // a ball
let source = ["upper", "lower", "edited"].includes(saved.source) ? saved.source : "upper";
let label = typeof saved.label === "string" ? saved.label : "";
let tool = "draw";
let reverse = false;
let rom = null; // {upper, lower} or {error}
let edited = null; // the charset editor's set
let selection = null; // {x0, y0, x1, y1}
let clip = null;
let pasting = false;
let textAt = null; // [x, y] while typing
let drag = null; // [x, y] where a line / rect / selection started
let preview = null; // cells of the line / rect being dragged
let hover = null;
const undo = [];

function remember() {
  u3k.setState({ chars, colors, border, background, pen, code, source, label });
}

function charset() {
  if (source === "edited") return edited || blankCharset();
  if (rom && rom.upper) return source === "lower" ? rom.lower : rom.upper;
  return edited || blankCharset();
}

function snapshot() {
  undo.push({ chars, colors, border, background });
  if (undo.length > MAX_UNDO) undo.shift();
}

function cellXY(px, py) {
  return [EDGE + px * 8, EDGE + py * 8];
}

function draw() {
  const set = charset();
  g.fillStyle = PALETTE[border];
  g.fillRect(0, 0, canvas.width, canvas.height);
  g.fillStyle = PALETTE[background];
  g.fillRect(EDGE, EDGE, 320, 200);
  const previewSet = new Set((preview || []).map(([x, y]) => y * COLS + x));
  for (let i = 0; i < CELLS; i++) {
    const [x, y] = cellXY(i % COLS, Math.floor(i / COLS));
    const ch = previewSet.has(i) ? code : chars[i];
    const fg = previewSet.has(i) ? PALETTE[pen] : PALETTE[colors[i]];
    drawChar(g, set, ch, x, y, 1, fg);
  }
  if (!(rom && rom.upper) && source !== "edited" && !edited) {
    g.fillStyle = "#fff";
    g.font = "10px sans-serif";
    g.fillText("No ROM character set (VICE not found): pick the charset editor's set", 6, 14);
  }
  g.lineWidth = 1;
  if (selection) {
    const [ax, bx] = [Math.min(selection.x0, selection.x1), Math.max(selection.x0, selection.x1)];
    const [ay, by] = [Math.min(selection.y0, selection.y1), Math.max(selection.y0, selection.y1)];
    g.strokeStyle = "#ff0";
    g.setLineDash([2, 2]);
    g.strokeRect(EDGE + ax * 8 + 0.5, EDGE + ay * 8 + 0.5, (bx - ax + 1) * 8 - 1, (by - ay + 1) * 8 - 1);
    g.setLineDash([]);
  }
  if (textAt) {
    const [x, y] = cellXY(textAt[0], textAt[1]);
    g.strokeStyle = "#fff";
    g.strokeRect(x + 0.5, y + 0.5, 7, 7);
  }
  if (pasting && clip && hover) {
    const [x, y] = cellXY(hover[0], hover[1]);
    g.strokeStyle = "#0ff";
    g.strokeRect(x + 0.5, y + 0.5, clip.w * 8 - 1, clip.h * 8 - 1);
  }
  drawPalette(set);
  const where = hover ? `cell ${hover[0]}, ${hover[1]}: $${chars[hover[1] * COLS + hover[0]].toString(16).padStart(2, "0")}` : "";
  $("info").textContent = `character $${code.toString(16).padStart(2, "0")} (${code})` +
    `, colour ${pen} ${NAMES[pen]}\n${where}`;
  $("source").textContent = label ? `From ${label}` : "Not read from the code yet: Into code writes a new screen at the caret";
  for (const b of document.querySelectorAll(".tool")) b.classList.toggle("on", b.dataset.tool === tool);
  $("reverse").classList.toggle("on", reverse);
  $("paste").classList.toggle("on", pasting);
  $("charset").value = source;
  remember();
}

function drawPalette(set) {
  p.fillStyle = PALETTE[background];
  p.fillRect(0, 0, 256, 256);
  for (let c = 0; c < 256; c++) drawChar(p, set, c, (c % 16) * 16, Math.floor(c / 16) * 16, 2, PALETTE[pen]);
  p.strokeStyle = background === 1 ? "#000" : "#fff";
  p.lineWidth = 2;
  p.strokeRect((code % 16) * 16 + 1, Math.floor(code / 16) * 16 + 1, 14, 14);
}

function colourSelect(text, get, set) {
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
  sel.value = String(get());
  sel.onchange = () => {
    set(Number(sel.value));
    draw();
  };
  wrap.append(sel);
  return wrap;
}

function colourBar() {
  $("colors").replaceChildren(
    colourSelect("Colour", () => pen, (v) => (pen = v)),
    colourSelect("Border", () => border, (v) => { snapshot(); border = v; }),
    colourSelect("Background", () => background, (v) => { snapshot(); background = v; }),
  );
}

function cellAt(ev) {
  const r = canvas.getBoundingClientRect();
  const px = ((ev.clientX - r.left) / r.width) * canvas.width - EDGE;
  const py = ((ev.clientY - r.top) / r.height) * canvas.height - EDGE;
  const x = Math.floor(px / 8);
  const y = Math.floor(py / 8);
  return x >= 0 && y >= 0 && x < COLS && y < ROWS ? [x, y] : null;
}

function plot(cells, paintOnly = false) {
  const nc = chars.slice();
  const nk = colors.slice();
  for (const [x, y] of cells) {
    if (x < 0 || y < 0 || x >= COLS || y >= ROWS) continue;
    if (!paintOnly) nc[y * COLS + x] = code;
    nk[y * COLS + x] = pen;
  }
  chars = nc;
  colors = nk;
}

let down = false;
canvas.addEventListener("contextmenu", (ev) => ev.preventDefault());
canvas.addEventListener("mousedown", (ev) => {
  canvas.focus();
  const at = cellAt(ev);
  if (!at) return;
  const [x, y] = at;
  if (ev.button === 2) { // pick
    code = chars[y * COLS + x];
    pen = colors[y * COLS + x];
    colourBar();
    draw();
    return;
  }
  if (pasting && clip) {
    snapshot();
    ({ chars, colors } = pasteBlock(chars, colors, clip, x, y));
    pasting = false;
    draw();
    return;
  }
  down = true;
  if (tool === "draw" || tool === "paint") {
    snapshot();
    plot([at], tool === "paint");
  } else if (tool === "fill") {
    snapshot();
    ({ chars, colors } = floodFill(chars, colors, x, y, code, pen));
    down = false;
  } else if (tool === "text") {
    textAt = [x, y];
    down = false;
  } else {
    drag = at;
    if (tool === "select") selection = { x0: x, y0: y, x1: x, y1: y };
  }
  draw();
});
canvas.addEventListener("mousemove", (ev) => {
  hover = cellAt(ev);
  if (down && hover) {
    if (tool === "draw" || tool === "paint") plot([hover], tool === "paint");
    else if (tool === "line" && drag) preview = linePoints(drag[0], drag[1], hover[0], hover[1]);
    else if (tool === "rect" && drag) preview = rectPoints(drag[0], drag[1], hover[0], hover[1]);
    else if (tool === "select" && selection) {
      selection.x1 = hover[0];
      selection.y1 = hover[1];
    }
  }
  draw();
});
window.addEventListener("mouseup", () => {
  if (down && preview) {
    snapshot();
    plot(preview);
  }
  down = false;
  drag = null;
  preview = null;
  draw();
});

function type(ev) {
  if (!textAt) return false;
  let [x, y] = textAt;
  if (ev.key === "Enter") {
    textAt = [0, Math.min(y + 1, ROWS - 1)];
  } else if (ev.key === "Backspace") {
    if (x > 0) x -= 1;
    else if (y > 0) [x, y] = [COLS - 1, y - 1];
    snapshot();
    chars = chars.slice();
    chars[y * COLS + x] = reverse ? 160 : 32;
    textAt = [x, y];
  } else if (ev.key.startsWith("Arrow")) {
    const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[ev.key];
    textAt = [Math.max(0, Math.min(COLS - 1, x + d[0])), Math.max(0, Math.min(ROWS - 1, y + d[1]))];
  } else {
    const sc = screenCode(ev.key, source === "lower", reverse);
    if (sc < 0) return false;
    snapshot();
    const nc = chars.slice();
    const nk = colors.slice();
    nc[y * COLS + x] = sc;
    nk[y * COLS + x] = pen;
    chars = nc;
    colors = nk;
    x += 1;
    if (x >= COLS) [x, y] = [0, Math.min(y + 1, ROWS - 1)];
    textAt = [x, y];
  }
  draw();
  return true;
}

function undoOne() {
  const last = undo.pop();
  if (!last) return;
  ({ chars, colors, border, background } = last);
  colourBar();
  draw();
}

function copySelection() {
  if (!selection) return;
  clip = copyBlock(chars, colors, selection.x0, selection.y0, selection.x1, selection.y1);
}

canvas.addEventListener("keydown", (ev) => {
  const mod = ev.ctrlKey || ev.metaKey;
  if (mod && ev.key.toLowerCase() === "z") undoOne();
  else if (mod && ev.key.toLowerCase() === "c") copySelection();
  else if (mod && ev.key.toLowerCase() === "v") { pasting = !!clip; draw(); }
  else if (ev.key === "Escape") { pasting = false; textAt = null; selection = null; draw(); }
  else if (!mod && tool === "text" && type(ev)) { /* typed */ }
  else return;
  ev.preventDefault();
});

paletteCanvas.addEventListener("mousedown", (ev) => {
  const r = paletteCanvas.getBoundingClientRect();
  const x = Math.floor(((ev.clientX - r.left) / r.width) * 16);
  const y = Math.floor(((ev.clientY - r.top) / r.height) * 16);
  if (x >= 0 && x < 16 && y >= 0 && y < 16) {
    code = y * 16 + x;
    if (tool === "text" || tool === "select" || tool === "paint") tool = "draw";
    draw();
  }
});

for (const b of document.querySelectorAll(".tool")) {
  b.onclick = () => {
    tool = b.dataset.tool;
    pasting = false;
    if (tool !== "text") textAt = null;
    if (tool !== "select") selection = null;
    draw();
    canvas.focus();
  };
}
$("copy").onclick = copySelection;
$("paste").onclick = () => { pasting = !!clip && !pasting; draw(); };
$("undo").onclick = undoOne;
$("clear").onclick = () => {
  snapshot();
  chars = new Array(CELLS).fill(32);
  colors = new Array(CELLS).fill(pen);
  draw();
};
$("reverse").onclick = () => { reverse = !reverse; draw(); };
$("charset").onchange = () => { source = $("charset").value; draw(); };
$("load").onclick = () => u3k.post({ kind: "load" });
$("insert").onclick = () => u3k.post({ kind: "insert", chars, colors, border, background });

u3k.onMessage((msg) => {
  if (!msg || typeof msg !== "object") return;
  if (msg.kind === "screen" && isByteList(msg.chars, CELLS) && isByteList(msg.colors, CELLS, 15) &&
      Number.isInteger(msg.border) && Number.isInteger(msg.background)) {
    snapshot();
    chars = msg.chars.slice();
    colors = msg.colors.slice();
    border = msg.border & 15;
    background = msg.background & 15;
    label = typeof msg.label === "string" ? msg.label.slice(0, 200) : "";
    colourBar();
    draw();
  } else if (msg.kind === "rom") {
    if (isByteList(msg.upper, 2048) && isByteList(msg.lower, 2048)) {
      rom = { upper: msg.upper, lower: msg.lower };
    } else {
      rom = { error: typeof msg.error === "string" ? msg.error.slice(0, 300) : "no ROM" };
    }
    for (const v of ["upper", "lower"]) {
      const o = $("charset").querySelector(`option[value="${v}"]`);
      o.disabled = !rom.upper;
    }
    if (!rom.upper && source !== "edited") source = "edited";
    draw();
  } else if (msg.kind === "charset" && isByteList(msg.bytes, 2048)) {
    edited = msg.bytes.slice();
    draw();
  }
});
colourBar();
draw();
u3k.post({ kind: "ready" });
