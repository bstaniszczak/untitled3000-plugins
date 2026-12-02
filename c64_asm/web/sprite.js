// The sprite editor: 24 x 21 hires or 12 x 21 multicolor pixels painted on a grid, written
// back to the code as 63 bytes. The plugin sends a sprite read from the selection
// ({kind: "sprite", bytes}) and gets {kind: "insert", bytes} back.
const $ = (id) => document.getElementById(id);
const grid = $("grid");
const preview = $("preview");
const info = $("info");
const paint = $("paint");
const g = grid.getContext("2d");
const p = preview.getContext("2d");

// the C64 palette (Pepto)
const PALETTE = ["#000000", "#ffffff", "#68372b", "#70a4b2", "#6f3d86", "#588d43", "#352879",
  "#b8c76f", "#6f4f25", "#433900", "#9a6759", "#444444", "#6c6c6c", "#9ad284", "#6c5eb5", "#959595"];
const NAMES = ["black", "white", "red", "cyan", "purple", "green", "blue", "yellow", "orange",
  "brown", "light red", "dark grey", "grey", "light green", "light blue", "light grey"];

const saved = u3k.state || {};
let bits = saved.bits || new Array(24 * 21).fill(0); // hires: 0/1 per pixel
let multi = !!saved.multi;
let colors = saved.colors || { bg: 6, sprite: 1, mc0: 2, mc1: 7 }; // 00 / 10 / 01 / 11
let pen = 1; // multicolor: 1 = 01 (mc0), 2 = 10 (sprite), 3 = 11 (mc1); hires: 1

function remember() {
  u3k.setState({ bits, multi, colors });
}

// multicolor pixel x (0..11) ↔ the two hires bits 2x, 2x+1 (left bit is the high bit)
function mcValue(x, y) {
  return (bits[y * 24 + 2 * x] << 1) | bits[y * 24 + 2 * x + 1];
}
function setMc(x, y, v) {
  bits[y * 24 + 2 * x] = (v >> 1) & 1;
  bits[y * 24 + 2 * x + 1] = v & 1;
}

function colorOf(x, y) {
  if (!multi) return bits[y * 24 + x] ? PALETTE[colors.sprite] : null;
  const v = mcValue(Math.floor(x / 2), y);
  return v === 0 ? null : PALETTE[[0, colors.mc0, colors.sprite, colors.mc1][v]];
}

function draw() {
  const cw = grid.width / 24;
  const ch = grid.height / 21;
  g.fillStyle = PALETTE[colors.bg];
  g.fillRect(0, 0, grid.width, grid.height);
  p.fillStyle = PALETTE[colors.bg];
  p.fillRect(0, 0, 48, 42);
  for (let y = 0; y < 21; y++) {
    for (let x = 0; x < 24; x++) {
      const c = colorOf(x, y);
      if (!c) continue;
      g.fillStyle = c;
      g.fillRect(x * cw, y * ch, cw, ch);
      p.fillStyle = c;
      p.fillRect(x * 2, y * 2, 2, 2);
    }
  }
  g.strokeStyle = "rgba(128,128,128,0.35)";
  g.lineWidth = 1;
  const step = multi ? 2 : 1;
  for (let x = 0; x <= 24; x += step) {
    g.beginPath();
    g.moveTo(x * cw + 0.5, 0);
    g.lineTo(x * cw + 0.5, grid.height);
    g.stroke();
  }
  for (let y = 0; y <= 21; y++) {
    g.beginPath();
    g.moveTo(0, y * ch + 0.5);
    g.lineTo(grid.width, y * ch + 0.5);
    g.stroke();
  }
  g.strokeStyle = "rgba(128,128,128,0.8)";
  for (const x of [8, 16]) {
    g.beginPath();
    g.moveTo(x * cw + 0.5, 0);
    g.lineTo(x * cw + 0.5, grid.height);
    g.stroke();
  }
  $("hires").classList.toggle("on", !multi);
  $("multi").classList.toggle("on", multi);
  info.textContent = multi
    ? `multicolor: $d01c bit on\n01 = $d025, 10 = sprite, 11 = $d026`
    : `hires: sprite colour $d027+n`;
  remember();
}

function swatch(label, key) {
  const wrap = document.createElement("label");
  wrap.className = "swatch";
  wrap.textContent = label;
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
  paint.replaceChildren();
  paint.append(swatch("Background", "bg"), swatch("Sprite", "sprite"));
  if (multi) {
    paint.append(swatch("$d025", "mc0"), swatch("$d026", "mc1"));
    for (const [v, name] of [[1, "01"], [2, "10"], [3, "11"]]) {
      const b = document.createElement("button");
      b.className = "pen" + (pen === v ? " on" : "");
      b.textContent = `pen ${name}`;
      b.onclick = () => {
        pen = v;
        pens();
      };
      paint.append(b);
    }
  }
}

let painting = null; // value painted while the mouse is down
function at(ev) {
  const r = grid.getBoundingClientRect();
  const x = Math.floor(((ev.clientX - r.left) / r.width) * 24);
  const y = Math.floor(((ev.clientY - r.top) / r.height) * 21);
  return x >= 0 && x < 24 && y >= 0 && y < 21 ? [x, y] : null;
}
function put(ev) {
  const xy = at(ev);
  if (!xy || painting === null) return;
  const [x, y] = xy;
  if (multi) setMc(Math.floor(x / 2), y, painting);
  else bits[y * 24 + x] = painting;
  draw();
}
grid.addEventListener("contextmenu", (ev) => ev.preventDefault());
grid.addEventListener("mousedown", (ev) => {
  painting = ev.button === 2 ? 0 : multi ? pen : 1;
  put(ev);
});
grid.addEventListener("mousemove", put);
window.addEventListener("mouseup", () => (painting = null));

function toBytes() {
  const out = [];
  for (let i = 0; i < 24 * 21; i += 8) {
    let b = 0;
    for (let k = 0; k < 8; k++) b = (b << 1) | bits[i + k];
    out.push(b);
  }
  return out;
}
function fromBytes(bytes) {
  bits = [];
  for (const b of bytes) for (let k = 7; k >= 0; k--) bits.push((b >> k) & 1);
  draw();
}

function transform(fn) {
  const next = new Array(24 * 21).fill(0);
  for (let y = 0; y < 21; y++) for (let x = 0; x < 24; x++) {
    const src = fn(x, y);
    if (src) next[y * 24 + x] = bits[src[1] * 24 + src[0]];
  }
  bits = next;
  draw();
}
const step = () => (multi ? 2 : 1); // a multicolor pixel is two bits wide
$("clear").onclick = () => { bits.fill(0); draw(); };
$("invert").onclick = () => { bits = bits.map((b) => 1 - b); draw(); };
$("fliph").onclick = () => transform((x, y) => [multi ? 23 - x + (x % 2 ? 1 : -1) : 23 - x, y]);
$("flipv").onclick = () => transform((x, y) => [x, 20 - y]);
$("left").onclick = () => transform((x, y) => (x + step() < 24 ? [x + step(), y] : null));
$("right").onclick = () => transform((x, y) => (x - step() >= 0 ? [x - step(), y] : null));
$("up").onclick = () => transform((x, y) => (y + 1 < 21 ? [x, y + 1] : null));
$("down").onclick = () => transform((x, y) => (y - 1 >= 0 ? [x, y - 1] : null));
$("hires").onclick = () => { multi = false; pens(); draw(); };
$("multi").onclick = () => { multi = true; pens(); draw(); };
$("load").onclick = () => u3k.post({ kind: "load" });
$("insert").onclick = () => u3k.post({ kind: "insert", bytes: toBytes(), multi });

u3k.onMessage((msg) => {
  if (msg && msg.kind === "sprite" && Array.isArray(msg.bytes) && msg.bytes.length === 63) {
    fromBytes(msg.bytes);
  }
});
pens();
draw();
u3k.post({ kind: "ready" });
